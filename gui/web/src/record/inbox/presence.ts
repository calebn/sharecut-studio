/**
 * One tab sends for all of them, so it has to know what every tab sees. Each
 * tab holds a lock named for each fact true of it; a closed or crashed tab
 * loses its locks and stops counting. Without a lock API every tab may send,
 * and goes by its own page.
 */

import { announce, type InboxDeps } from "./ports";
import { toHex } from "./wire";

const FACTS = ["visible", "capturing", "hostReachable"] as const;
export type PageFact = (typeof FACTS)[number];
/** True when the fact holds in any tab of this guest. */
export type PageFacts = Record<PageFact, boolean>;

type PresenceDeps = Pick<
  InboxDeps,
  | "locks"
  | "channel"
  | "sessionId"
  | "participantId"
  | "random"
  | "tab"
  | PageFact
>;

/** The channel the tabs of one guest tell each other on. */
export function inboxChannelName(
  sessionId: string,
  participantId: string,
): string {
  return `sharecut-guest-inbox:${sessionId}:${participantId}`;
}

export function createPresence(deps: PresenceDeps, changed: () => void) {
  const { locks } = deps;
  const prefix = `sharecut-guest-inbox-page:${deps.sessionId}:${deps.participantId}:`;
  /* A page may hold through two of these: it must not see itself as two. */
  const tab = deps.tab ?? toHex(deps.random(8));
  const instance = toHex(deps.random(4));
  const mine = new Map<PageFact, AbortController>();
  const others = new Set<PageFact>();
  /** Other tabs' locks this one is queued behind, and those since let go. */
  const watched = new Set<string>();
  const freed = new Set<string>();
  const stopping = new AbortController();
  let holds = 0;

  const hold = (fact: PageFact): void => {
    if (!locks) return;
    const release = new AbortController();
    const { signal } = release;
    mine.set(fact, release);
    /* A new name each time, so one let go is never taken again. */
    holds += 1;
    locks
      .request(
        `${prefix}${fact}:${tab}:${instance}:${holds}`,
        { signal },
        async () => {
          if (signal.aborted) return;
          announce(deps.channel);
          await new Promise((resolve) =>
            signal.addEventListener("abort", resolve, { once: true }),
          );
        },
      )
      .then(() => announce(deps.channel))
      .catch(() => undefined);
  };

  /**
   * A tab that closes says nothing, and a list of held locks can lag behind a
   * release. Being granted the lock is the news that it went.
   */
  const watch = (name: string): void => {
    if (!locks || watched.has(name)) return;
    watched.add(name);
    locks
      .request(name, { signal: stopping.signal }, async () => {})
      .then(() => {
        freed.add(name);
        changed();
      })
      .catch(() => undefined);
  };

  const drop = (fact: PageFact): void => {
    mine.get(fact)?.abort();
    mine.delete(fact);
  };

  const get = (fact: PageFact): boolean => deps[fact].get() || others.has(fact);

  return {
    get,

    /** True when the last read found the fact in another tab. */
    elsewhere: (fact: PageFact): boolean => others.has(fact),

    /** Publishes this tab's facts and reads the other tabs'. */
    async read(): Promise<PageFacts> {
      for (const fact of FACTS) {
        const own = deps[fact].get();
        if (own && !mine.has(fact)) hold(fact);
        else if (!own && mine.has(fact)) drop(fact);
      }
      /* A query that fails leaves what the last one found. */
      const names = locks ? await locks.held().catch(() => null) : null;
      for (const fact of names ? FACTS : []) {
        const elsewhere = (names ?? []).filter(
          (name) =>
            name.startsWith(`${prefix}${fact}:`) &&
            !name.startsWith(`${prefix}${fact}:${tab}:`) &&
            !freed.has(name),
        );
        elsewhere.forEach(watch);
        if (elsewhere.length) others.add(fact);
        else others.delete(fact);
      }
      return {
        visible: get("visible"),
        capturing: get("capturing"),
        hostReachable: get("hostReachable"),
      };
    },

    stop(): void {
      stopping.abort();
      for (const fact of FACTS) drop(fact);
    },
  };
}

export type Presence = ReturnType<typeof createPresence>;
