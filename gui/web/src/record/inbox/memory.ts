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
  /** Paused refusals in a row. Its own count, so an outage adds nothing. */
  pausedStep: number;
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
  /** What the last sender could not send, by path, until this one has tried. */
  const carried = new Map<string, Unusable>();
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
        pausedStep: 0,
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
    carried,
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
     * A new sender knows what the last one stored: since when the broker has
     * been silent, what it refused and which files cannot be sent. A reload
     * makes none of it untrue, and the next answer replaces it. A temporary
     * refusal is only a retry, so it is not kept.
     */
    adopt(status: SendingStatus | null): void {
      if (!status) return;
      broker.silentSince = status.silentSince;
      for (const [wavPath, file] of Object.entries(status.unusable)) {
        carried.set(wavPath, file);
      }
      for (const [hash, fact] of Object.entries(status.items)) {
        const found = item(`${ATTEMPT}${hash}`);
        found.silentSince = fact.silentSince ?? null;
        found.putFailingSince = fact.putFailingSince ?? null;
        found.parts = new Set(fact.parts);
        const reason = fact.refused && REASON_CLASS[fact.refused.reason];
        if (reason !== "paused" && reason !== "stuck") continue;
        found.refused = fact.refused ?? null;
        /* The intent asks about it again. */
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
      carried.clear();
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
        unusable: Object.fromEntries([
          ...carried,
          ...[...unusable.values()].map(
            ({ wavPath, ...rest }) => [wavPath, rest] as const,
          ),
        ]),
      };
    },
  };
}

export type Memory = ReturnType<typeof createMemory>;
