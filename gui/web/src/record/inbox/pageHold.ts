/**
 * A recovery tab's hold, published whether or not it runs a client: a tab
 * opened without the link still sends to the host, and the tab that has the
 * link must not send beside it.
 */

import { browserChannel, browserLocks } from "./ports";
import { createPresence, inboxChannelName } from "./presence";
import type { Signal } from "./schedule";

const NEVER: Signal = { get: () => false, subscribe: () => () => {} };

/** Holds while `held` is true. Call the result to let go. */
export function publishPageHold(
  sessionId: string,
  participantId: string,
  held: Signal,
  tab: string,
): () => void {
  const presence = createPresence(
    {
      locks: browserLocks(),
      channel: browserChannel(inboxChannelName(sessionId, participantId)),
      sessionId,
      participantId,
      tab,
      random: (size) => crypto.getRandomValues(new Uint8Array(size)),
      visible: NEVER,
      capturing: NEVER,
      hostReachable: held,
    },
    () => {},
  );
  const publish = () => void presence.read();
  const unsubscribe = held.subscribe(publish);
  publish();
  return () => {
    unsubscribe();
    presence.stop();
  };
}
