/** The browser's Web Locks and BroadcastChannel, shaped as the inbox takes them. */

import type { InboxChannel, LeaseLocks } from "./inbox";

/** Null when there is no lock API: the client then runs without a lease. */
export function browserLocks(
  locks: LockManager | undefined = globalThis.navigator?.locks,
): LeaseLocks | null {
  if (!locks) return null;
  return {
    request: (name, { signal }, run) =>
      locks.request(name, { mode: "exclusive", signal }, run),
  };
}

export function browserChannel(name: string): InboxChannel | null {
  if (typeof BroadcastChannel === "undefined") return null;
  const channel = new BroadcastChannel(name);
  return {
    post: () => channel.postMessage(null),
    listen(run) {
      channel.addEventListener("message", run);
      return () => {
        channel.removeEventListener("message", run);
        channel.close();
      };
    },
  };
}
