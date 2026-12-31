import type { InboxBroker } from "./broker";

/**
 * No shipped page reaches a broker, so every build has the guest inbox off. The
 * recovery bootstrap may name an origin; nothing here reads it.
 */
export function inboxBroker(): InboxBroker | null {
  return null;
}
