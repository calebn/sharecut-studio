/** What the guest inbox client is given by the page. */

import type { ByteSink } from "../keeper/store";
import type { AttemptStore } from "./attemptStore";
import type { InboxBroker } from "./broker";
import type { DigestWav } from "./digestClient";
import type { Clock, Signal, Subscribable } from "./schedule";

export type LeaseLocks = {
  request(
    name: string,
    options: { signal: AbortSignal },
    run: () => Promise<void>,
  ): Promise<void>;
  /** The names of the locks any tab holds now. */
  held(): Promise<string[]>;
};

export type InboxChannel = {
  post(): void;
  listen(run: () => void): () => void;
  close(): void;
};

export type InboxDeps = {
  broker: InboxBroker;
  store: AttemptStore;
  sink: ByteSink;
  digest: DigestWav;
  random: (size: number) => Uint8Array;
  clock: Clock;
  jitter: () => number;
  locks: LeaseLocks | null;
  /** Opened at each start, closed at each stop. */
  channel: (() => InboxChannel) | null;
  sessionId: string;
  participantId: string;
  /** This page's name among the tabs; one is made up when absent. */
  tab?: string;
  online: Signal;
  /** These three are this tab's own; the client adds what other tabs hold. */
  visible: Signal;
  capturing: Signal;
  hostReachable: Signal;
  /** A recording was finished, or a local file changed. */
  filesChanged: Subscribable;
  inputDevice: () => string;
  persist: () => Promise<boolean>;
};

/** Null when there is no lock API: the client then runs without a lease. */
export function browserLocks(
  locks: LockManager | undefined = globalThis.navigator?.locks,
): LeaseLocks | null {
  if (!locks) return null;
  return {
    request: (name, { signal }, run) =>
      locks.request(name, { mode: "exclusive", signal }, run),
    async held() {
      const { held = [] } = await locks.query();
      return held.map((lock) => lock.name ?? "");
    },
  };
}

/** Tells the other tabs that something changed. */
export function announce(open: InboxDeps["channel"]): void {
  const channel = open?.();
  channel?.post();
  channel?.close();
}

export function browserChannel(name: string): (() => InboxChannel) | null {
  if (typeof BroadcastChannel === "undefined") return null;
  return () => {
    const channel = new BroadcastChannel(name);
    return {
      post: () => channel.postMessage(null),
      listen(run) {
        channel.addEventListener("message", run);
        return () => channel.removeEventListener("message", run);
      },
      close: () => channel.close(),
    };
  };
}
