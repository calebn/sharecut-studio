/**
 * The broker port and the strict decoder for what it says. Nothing here fetches.
 * A reply the client cannot read is `unreachable`: it never closes or saves.
 */

import {
  CLOSE_CAUSES,
  type NextAttempt,
  REFUSAL_REASONS,
  REVOCATION_KINDS,
  type Refused,
  type Unreachable,
  type WireState,
} from "./policy";
import type { Sealed } from "./seal";
import { fromHex } from "./wire";

export type Auth = { capabilityId: Uint8Array; capToken: Uint8Array };
export type Snapshot = {
  attempt: string;
  state: WireState | null;
  next: Exclude<NextAttempt, Unreachable>;
};
export type Reply<T> =
  | { kind: "ok"; value: T; snapshot: Snapshot }
  | { kind: "refused"; refused: Refused; snapshot: Snapshot }
  | { kind: "unreachable"; retryAfterMs: number | null };
export type Target = { kind: "part"; seq: number } | { kind: "manifest" };
export type PresignedPut = {
  url: string;
  headers: Record<string, string>;
  expiresMs: number;
};
export type PutResult = "stored" | "exists" | "expired" | "failed";
/**
 * A suite 2 link's public keys, `inbox_pk || recovery_pk` (2432 bytes), as the
 * broker holds them from Studio's registration. They are checked against the
 * link's pins before any use, so the broker cannot swap them.
 */
export type KeysReply =
  | { kind: "ok"; publicKeys: Uint8Array }
  | { kind: "refused"; refused: Refused }
  | { kind: "unreachable"; retryAfterMs: number | null };

export interface InboxBroker {
  intent(
    auth: Auth,
    header: Uint8Array,
    signal: AbortSignal,
  ): Promise<Reply<null>>;
  presign(
    auth: Auth,
    attempt: string,
    target: Target,
    ctLen: number,
    ctSha256: Uint8Array,
    signal: AbortSignal,
  ): Promise<Reply<PresignedPut>>;
  put(url: PresignedPut, body: Sealed, signal: AbortSignal): Promise<PutResult>;
  complete(
    auth: Auth,
    attempt: string,
    signal: AbortSignal,
  ): Promise<Reply<null>>;
  status(
    auth: Auth,
    headers: readonly Uint8Array[],
    signal: AbortSignal,
  ): Promise<Reply<null>[]>;
  withdraw(
    auth: Auth,
    takeRef: Uint8Array,
    signal: AbortSignal,
  ): Promise<Reply<null>>;
  keys(auth: Auth, signal: AbortSignal): Promise<KeysReply>;
}

/** What the reply must be about. `attempt` is null for a take-wide answer. */
export type Expected = { attempt: string | null; partCount: number };

type Fields = Record<string, unknown>;

function fields(value: unknown): Fields | null {
  return typeof value === "object" && value !== null && !Array.isArray(value)
    ? (value as Fields)
    : null;
}

function oneOf<T extends string>(
  list: readonly T[],
  value: unknown,
): value is T {
  return (list as readonly unknown[]).includes(value);
}

function isCount(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
}

export function decodeRefused(value: unknown): Refused | null {
  const raw = fields(value);
  if (!raw || !oneOf(REFUSAL_REASONS, raw.reason)) return null;
  const revocation = raw.revocation ?? null;
  if (revocation !== null && !oneOf(REVOCATION_KINDS, revocation)) return null;
  return { kind: "refused", reason: raw.reason, revocation };
}

export function decodeState(
  value: unknown,
  partCount: number,
): WireState | null {
  const raw = fields(value);
  if (!raw) return null;
  switch (raw.kind) {
    case "uploading": {
      const { parts, manifestStaged } = raw;
      if (!Array.isArray(parts) || typeof manifestStaged !== "boolean") {
        return null;
      }
      const inRange = parts.every((seq) => isCount(seq) && seq < partCount);
      return inRange
        ? { kind: "uploading", parts: parts as number[], manifestStaged }
        : null;
    }
    case "staged":
    case "picked_up":
    case "needs_review":
      return { kind: raw.kind };
    case "saved": {
      const mac = raw.savedMac;
      return typeof mac === "string" && /^[0-9a-f]{64}$/.test(mac)
        ? { kind: "saved", savedMac: fromHex(mac) }
        : null;
    }
    case "closed": {
      const detail = raw.detail ?? null;
      return oneOf(CLOSE_CAUSES, raw.cause) &&
        (detail === null || typeof detail === "string")
        ? { kind: "closed", cause: raw.cause, detail }
        : null;
    }
    default:
      return null;
  }
}

function decodeSnapshot(value: unknown, expected: Expected): Snapshot | null {
  const raw = fields(value);
  if (!raw || typeof raw.attempt !== "string") return null;
  if (expected.attempt !== null && raw.attempt !== expected.attempt) {
    return null;
  }
  const state =
    raw.state === null ? null : decodeState(raw.state, expected.partCount);
  if (raw.state !== null && !state) return null;
  const next = fields(raw.next);
  if (!next) return null;
  const refused = next.kind === "refused" ? decodeRefused(next) : null;
  if (next.kind !== "grant" && !refused) return null;
  return {
    attempt: raw.attempt,
    state,
    next: refused ?? { kind: "grant" },
  };
}

export function decodePresigned(value: unknown): PresignedPut | undefined {
  const raw = fields(value);
  const headers = fields(raw?.headers);
  if (
    !raw ||
    typeof raw.url !== "string" ||
    !isCount(raw.expiresMs) ||
    !headers ||
    !Object.values(headers).every((item) => typeof item === "string")
  ) {
    return undefined;
  }
  return {
    url: raw.url,
    headers: headers as Record<string, string>,
    expiresMs: raw.expiresMs,
  };
}

const UNREADABLE = { kind: "unreachable", retryAfterMs: null } as const;

/** What a `keys` reply says. Only the length is checked here; the pins later. */
export function decodeKeys(value: unknown): KeysReply {
  const raw = fields(value);
  if (raw?.kind === "ok") {
    const hex = raw.publicKeys;
    return typeof hex === "string" && /^([0-9a-f]{2}){2432}$/.test(hex)
      ? { kind: "ok", publicKeys: fromHex(hex) }
      : UNREADABLE;
  }
  if (raw?.kind === "refused") {
    const refused = decodeRefused(raw.refused);
    return refused ? { kind: "refused", refused } : UNREADABLE;
  }
  return UNREADABLE;
}
/** However long a broker asks, the client looks again within this. */
const MAX_RETRY_AFTER_MS = 15 * 60_000;

/** `decodeValue` returns undefined when the value of an `ok` reply is wrong. */
export function decodeReply<T>(
  value: unknown,
  expected: Expected,
  decodeValue: (raw: unknown) => T | undefined,
): Reply<T> {
  const raw = fields(value);
  if (!raw) return UNREADABLE;
  if (raw.kind === "unreachable") {
    return isCount(raw.retryAfterMs)
      ? {
          kind: "unreachable",
          retryAfterMs: Math.min(raw.retryAfterMs, MAX_RETRY_AFTER_MS),
        }
      : UNREADABLE;
  }
  const snapshot = decodeSnapshot(raw.snapshot, expected);
  if (!snapshot) return UNREADABLE;
  if (raw.kind === "refused") {
    const refused = decodeRefused(raw.refused);
    return refused ? { kind: "refused", refused, snapshot } : UNREADABLE;
  }
  if (raw.kind !== "ok") return UNREADABLE;
  const decoded = decodeValue(raw.value);
  return decoded === undefined
    ? UNREADABLE
    : { kind: "ok", value: decoded, snapshot };
}
