/** The guests of the model, and the ports of theirs that bad luck can reach. */

import type { LinkKeys } from "./fakeBroker";
import { LINK } from "./rig";

export const GUESTS = [
  { sessionId: "sess-1", participantId: "p_0a1b2c3d" },
  { sessionId: "sess-1", participantId: "p_ffffffff" },
  { sessionId: "sess-2", participantId: "p_0a1b2c3d" },
] as const;

/** `delay` answers after a later step; `late` acts now and answers then. */
export type FaultMode = "before" | "after" | "unreadable" | "delay" | "late";

export const BROKER_PORTS = [
  "intent",
  "presign",
  "put",
  "complete",
  "status",
  "withdraw",
] as const;
export const SINK_PORTS = ["read", "readBlob"] as const;
/** Ports whose answer can be held while other things happen. */
export const SLOW_PORTS: readonly string[] = [...BROKER_PORTS, "digest"];
export const STORE_PORTS = [
  "links",
  "currents",
  "freeze",
  "get",
  "all",
  "commit",
  "stamp",
  "withdraw",
  "withdrawals",
  "confirmWithdrawal",
  "requests",
  "requestTryNow",
  "requestRestart",
  "status",
  "putStatus",
] as const;
export type Port =
  | "digest"
  | (typeof BROKER_PORTS)[number]
  | (typeof SINK_PORTS)[number]
  | (typeof STORE_PORTS)[number];

/* The model's own, so a product that names takes wrongly is not followed. */
export const takeKey = (guest: string, take: number): string =>
  `${guest}/${take}`;

export const link = (guest: number, which: number): LinkKeys => ({
  ...LINK,
  sessionId: GUESTS[guest]?.sessionId as string,
  capabilityId: new Uint8Array(16).fill(16 * (guest + 1) + which),
  linkSecret: new Uint8Array(32).fill(16 * (guest + 1) + which),
});

export const guestKey = (guest: number): string => {
  const who = GUESTS[guest] as (typeof GUESTS)[number];
  return `${who.sessionId}/${who.participantId}`;
};

/** Port calls set to fail, and the answers being held back. */
export function createFaults() {
  const armed: { port: Port; mode: FaultMode }[] = [];
  const held: (() => void)[] = [];
  const fault = (port: Port) => {
    const at = armed.findIndex((entry) => entry.port === port);
    return at < 0 ? null : (armed.splice(at, 1)[0]?.mode ?? null);
  };

  const later = () =>
    new Promise<void>((resolve) => {
      held.push(resolve);
    });

  function faulted<T extends object>(
    target: T,
    names: readonly (Port & keyof T)[],
    failure: (name: Port) => unknown,
  ): T {
    const wrapped = Object.create(target) as T;
    for (const name of names) {
      const real = (
        target[name] as (...args: unknown[]) => Promise<unknown>
      ).bind(target);
      Object.defineProperty(wrapped, name, {
        value: async (...args: unknown[]) => {
          const mode = fault(name);
          if (mode === "before") return failure(name);
          if (mode === "after") {
            await real(...args);
            return failure(name);
          }
          if (mode === "delay") {
            await later();
            /* An aborted request is never sent. */
            const last = args.at(-1);
            if (last instanceof AbortSignal && last.aborted) {
              return failure(name);
            }
          }
          const result = await real(...args);
          if (mode === "late") await later();
          if (mode === "unreadable" && Array.isArray(result)) {
            const [, ...rest] = result;
            return [{ kind: "unreachable", retryAfterMs: null }, ...rest];
          }
          return result;
        },
      });
    }
    return wrapped;
  }

  return { armed, held, fault, later, faulted };
}

/** A readable reply that says the broker never reserved anything. */
export const emptied = (result: unknown): unknown => {
  if (Array.isArray(result)) return result.map(emptied);
  const reply = result as { snapshot?: object };
  return reply.snapshot
    ? { ...reply, snapshot: { ...reply.snapshot, state: null } }
    : reply;
};
