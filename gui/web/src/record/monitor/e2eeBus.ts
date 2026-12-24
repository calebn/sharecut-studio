/**
 * Carries the live room's encryption key messages from the record socket to
 * the media server connection (#6557), as `signalBus.ts` carries `Signal`.
 * A message that arrives before anyone listens is held for a few seconds, the
 * newest one per sender, since a hello or a seal sent again replaces the last;
 * an older one could be from a room this page has since left.
 */

/**
 * Why a person's page can't hear the room (`cant`): its browser can't
 * encrypt, its link has no keys, or its browser refused to encrypt a track
 * once in the room. The same as `CantHearReason` in
 * `system/roomAlertModel.ts`, kept here so this module imports nothing.
 */
export type CantHearReason = "unsupported" | "no-link-keys" | "encrypt-failed";

const CANT_HEAR_REASONS: ReadonlySet<unknown> = new Set<CantHearReason>([
  "unsupported",
  "no-link-keys",
  "encrypt-failed",
]);

export type RecordE2ee =
  | {
      type: "E2ee";
      plane?: "record";
      from: string;
      to: string;
      kind: "hello";
      public_key: string;
      proof: string;
    }
  | {
      type: "E2ee";
      plane?: "record";
      from: string;
      to: string;
      kind: "key";
      wrapped: Record<string, unknown>;
    }
  | {
      type: "E2ee";
      plane?: "record";
      from: string;
      to: string;
      kind: "cant";
      reason: CantHearReason;
    };

const listeners = new Set<(msg: RecordE2ee) => void>();
const held = new Map<string, { msg: RecordE2ee; at: number }>();
const HELD_MAX = 32;
export const HELD_MS = 5_000;

export function isRecordE2ee(msg: unknown): msg is RecordE2ee {
  if (!msg || typeof msg !== "object") return false;
  const row = msg as Record<string, unknown>;
  if (
    row.type !== "E2ee" ||
    typeof row.from !== "string" ||
    typeof row.to !== "string"
  ) {
    return false;
  }
  if (row.kind === "hello") {
    return typeof row.public_key === "string" && typeof row.proof === "string";
  }
  if (row.kind === "cant") {
    return CANT_HEAR_REASONS.has(row.reason);
  }
  return (
    row.kind === "key" &&
    typeof row.wrapped === "object" &&
    row.wrapped !== null
  );
}

export function emitRecordE2ee(msg: RecordE2ee): void {
  if (listeners.size === 0) {
    held.delete(msg.from);
    held.set(msg.from, { msg, at: Date.now() });
    while (held.size > HELD_MAX) {
      const oldest = held.keys().next().value as string;
      held.delete(oldest);
    }
    return;
  }
  for (const listener of [...listeners]) listener(msg);
}

export function subscribeRecordE2ee(
  listener: (msg: RecordE2ee) => void,
): () => void {
  listeners.add(listener);
  const fresh = Date.now() - HELD_MS;
  const queued = [...held.values()]
    .filter((row) => row.at >= fresh)
    .map((row) => row.msg);
  held.clear();
  for (const msg of queued) listener(msg);
  return () => {
    listeners.delete(listener);
  };
}
