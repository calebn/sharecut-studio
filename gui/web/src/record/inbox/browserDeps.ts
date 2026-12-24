/**
 * The guest inbox client on this browser's own storage, locks and worker. It is
 * the only module the page loads lazily: everything the inbox needs comes with
 * it, while the host can still serve it.
 */

import type { ByteSink } from "../keeper/store";
import { createAttemptStore } from "./attemptStore";
import type { InboxBroker } from "./broker";
import { createDigestClient } from "./digestClient";
import { createGuestInbox, type GuestInbox, inboxSupported } from "./inbox";
import { browserChannel, browserLocks } from "./ports";
import { inboxChannelName } from "./presence";
import {
  browserSignals,
  type Signal,
  type Subscribable,
  systemClock,
} from "./schedule";
import { parseFragment, WAV_HEADER_LEN } from "./wire";

export type OpenInboxArgs = {
  broker: InboxBroker;
  sink: () => Promise<ByteSink>;
  sessionId: string;
  participantId: string;
  /** The name this page's hold is already published under. */
  tab: string;
  hostReachable: Signal;
  filesChanged: Subscribable;
  /** What follows the page's `#ib=`. It is a secret: never log it. */
  fragment: string;
};

/** Null when this browser cannot run the inbox. */
export async function openBrowserInbox(
  args: OpenInboxArgs,
): Promise<GuestInbox | null> {
  if (!inboxSupported()) return null;
  /* A malformed link costs no worker. */
  parseFragment(args.fragment);
  const digest = createDigestClient();
  const sink = await args.sink();
  /* The worker is served by the host: fetch it while the host is there. */
  await digest(new Blob([new Uint8Array(WAV_HEADER_LEN)]));
  const { online, visible } = browserSignals();
  const inbox = createGuestInbox({
    broker: args.broker,
    store: createAttemptStore(),
    sink,
    digest,
    random: (size) => crypto.getRandomValues(new Uint8Array(size)),
    clock: systemClock,
    jitter: Math.random,
    locks: browserLocks(),
    channel: browserChannel(
      inboxChannelName(args.sessionId, args.participantId),
    ),
    sessionId: args.sessionId,
    participantId: args.participantId,
    tab: args.tab,
    online,
    visible,
    capturing: { get: () => false, subscribe: () => () => {} },
    hostReachable: args.hostReachable,
    filesChanged: args.filesChanged,
    inputDevice: () => "",
    persist: async () => (await navigator.storage.persist?.()) ?? false,
  });
  await inbox.openLink(args.fragment);
  await inbox.start();
  return inbox;
}
