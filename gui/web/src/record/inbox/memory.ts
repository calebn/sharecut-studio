/**
 * What one page remembers between passes: each item's next try, what it is
 * waiting out, and since when the broker has been silent. Nothing here is
 * durable.
 */

import { REASON_CLASS, type Refused } from "./policy";
import type { ItemStatus, SendingStatus, Unusable } from "./records";
import {
  type Clock,
  type Deadline,
  type DelayKind,
  deadline,
} from "./schedule";

export type ItemMemory = {
  retryAt: Deadline | null;
  pollAt: Deadline | null;
  stuck: boolean;
  spent: boolean;
  /** Failures in a row, for the backoff. */
  step: number;
  /** Runs in a row that changed nothing. */
  stalls: number;
  pollStep: number;
  /** Stored parts seen last, so progress resets the backoff. */
  landed: number;
  replay: boolean;
  refused: Refused | null;
  silentSince: number | null;
  putFailingSince: number | null;
  parts: Set<number>;
};

export type Readable = { kind: string; retryAfterMs?: number | null };

const ATTEMPT = "attempt:";

export function createMemory(clock: Clock, jitter: () => number) {
  const items = new Map<string, ItemMemory>();
  /** By file version, so a changed file is tried again. */
  const unusable = new Map<string, Unusable & { wavPath: string }>();
  const broker = {
    silentSince: null as number | null,
    answeredAtMs: null as number | null,
    step: 0,
    probeAt: null as Deadline | null,
    /** The item that probed last; the next one takes the turn. */
    after: "",
  };

  const item = (id: string): ItemMemory => {
    let found = items.get(id);
    if (!found) {
      found = {
        retryAt: null,
        pollAt: null,
        stuck: false,
        spent: false,
        step: 0,
        stalls: 0,
        pollStep: 0,
        landed: 0,
        replay: false,
        refused: null,
        silentSince: null,
        putFailingSince: null,
        parts: new Set(),
      };
      items.set(id, found);
    }
    return found;
  };

  const later = (
    kind: DelayKind,
    step: number,
    retryAfterMs: number | null = null,
  ): Deadline => deadline(clock, kind, step, jitter, retryAfterMs);

  return {
    item,
    items,
    unusable,
    broker,
    later,

    /** One call's replies. Any readable one means the broker answers. */
    heard(replies: readonly Readable[]): void {
      if (replies.some((reply) => reply.kind !== "unreachable")) {
        broker.silentSince = null;
        broker.answeredAtMs = clock.now();
        broker.step = 0;
        broker.probeAt = null;
        return;
      }
      broker.silentSince ??= clock.now();
      broker.probeAt = later(
        "unreachable",
        broker.step,
        replies[0]?.retryAfterMs ?? null,
      );
      broker.step += 1;
    },

    /**
     * A new sender keeps the lasting refusals the last one stored: nothing has
     * lifted them, and without them a row would promise that the upload goes on.
     * A paused one is asked about again with the intent.
     */
    adopt(status: SendingStatus | null): void {
      for (const [hash, { refused }] of Object.entries(status?.items ?? {})) {
        if (!refused) continue;
        const reason = REASON_CLASS[refused.reason];
        if (reason !== "paused" && reason !== "stuck") continue;
        const found = item(`${ATTEMPT}${hash}`);
        found.refused = refused;
        found.replay = reason === "paused";
      }
    },

    /** A wake, or Try now, which also gives the stuck ones one more go. */
    hurry(includeStuck: boolean): void {
      broker.probeAt = null;
      for (const found of items.values()) {
        found.retryAt = null;
        found.pollAt = null;
        if (includeStuck) found.stuck = false;
      }
    },

    filesChanged(): void {
      unusable.clear();
      for (const [id, found] of items) {
        found.spent = false;
        if (id.startsWith("file:")) found.retryAt = null;
      }
    },

    status(): SendingStatus {
      const facts: Record<string, ItemStatus> = {};
      for (const [id, found] of items) {
        if (!id.startsWith(ATTEMPT)) continue;
        const fact: ItemStatus = {
          ...(found.silentSince === null
            ? {}
            : { silentSince: found.silentSince }),
          ...(found.putFailingSince === null
            ? {}
            : { putFailingSince: found.putFailingSince }),
          ...(found.refused ? { refused: found.refused } : {}),
          ...(found.parts.size
            ? { parts: [...found.parts].sort((a, b) => a - b) }
            : {}),
        };
        if (Object.keys(fact).length) facts[id.slice(ATTEMPT.length)] = fact;
      }
      return {
        silentSince: broker.silentSince,
        answeredAtMs: broker.answeredAtMs,
        items: facts,
        unusable: Object.fromEntries(
          [...unusable.values()].map(({ wavPath, ...rest }) => [wavPath, rest]),
        ),
      };
    },
  };
}

export type Memory = ReturnType<typeof createMemory>;
