/** Where the recovery page gets its broker. */

import type { InboxBroker } from "./broker";

/**
 * No broker exists yet, so every shipped build has the guest inbox off. There is
 * deliberately no URL, environment or storage switch.
 */
export function inboxBroker(): InboxBroker | null {
  return null;
}
