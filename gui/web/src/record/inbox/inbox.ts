/**
 * The guest inbox client. An action writes what the guest asked for to the
 * store and pokes the loop; it does nothing else. One tab sends at a time, and
 * every tab can read and ask.
 */

import { sha256 } from "@noble/hashes/sha2.js";
import { wrapContentKey } from "./hpke";
import { createLoop, type InboxSnapshot, type Loop } from "./loop";
import { announce, type InboxDeps } from "./ports";
import { disclosureText } from "./receipt";
import type { LinkRecord } from "./records";
import {
  concatBytes,
  InboxFormatError,
  isPinned,
  parseFragment,
  toHex,
} from "./wire";

export type { InboxSnapshot } from "./loop";
export type { InboxDeps } from "./ports";
export type { AcceptancePrompt, InboxItem } from "./view";

export type GuestInbox = ReturnType<typeof createGuestInbox>;

export function inboxSupported(scope: typeof globalThis = globalThis): boolean {
  return (
    scope.isSecureContext === true &&
    scope.crypto?.subtle !== undefined &&
    scope.indexedDB !== undefined &&
    scope.navigator?.storage?.getDirectory !== undefined
  );
}

function disclosureOf(hostName: string): {
  text: string;
  textSha256: string;
} {
  const text = disclosureText(hostName);
  const textSha256 = toHex(sha256(new TextEncoder().encode(text)));
  return { text, textSha256 };
}

export function createGuestInbox(deps: InboxDeps) {
  const { clock, store } = deps;
  const guest = `${deps.sessionId}/${deps.participantId}`;
  const listeners = new Set<() => void>();
  let loop: Loop | null = null;
  let snapshot: InboxSnapshot = {
    items: [],
    needsAcceptance: null,
    leader: false,
    blocked: false,
    heldElsewhere: false,
  };

  const publish = (next: InboxSnapshot): void => {
    snapshot = next;
    for (const listener of listeners) {
      try {
        listener();
      } catch {
        /* A screen that fails to draw must not stop the upload. */
      }
    }
  };

  /** Publishes what was just written, here and in the other tabs. */
  const changed = async (): Promise<void> => {
    if (loop) loop.announce();
    else announce(deps.channel);
    await loop?.poke();
  };

  /**
   * One action's writes, then a pass. A rejected one gets the pass too, so rows
   * stop offering it once the database cannot be read.
   */
  const act = async (write: () => Promise<unknown>): Promise<void> => {
    try {
      await write();
    } finally {
      await changed();
    }
  };

  const ours = async (): Promise<LinkRecord[]> =>
    (await store.links()).filter(
      (link) =>
        link.sessionId === deps.sessionId &&
        link.participantId === deps.participantId,
    );

  return {
    /**
     * Remembers a link, refusing a key nothing can be wrapped to, and returns
     * what accepting it takes. Nothing is sent under it until it is accepted.
     */
    async openLink(fragment: string): Promise<string> {
      const parsed = parseFragment(fragment);
      if (isPinned(parsed)) {
        throw new InboxFormatError(
          "inbox_bad_fragment",
          "a version 2 link's keys cannot be fetched yet",
        );
      }
      const { linkSecret, inboxPk, recoveryPk } = parsed;
      const trial = deps.random(32);
      const info = new Uint8Array(0);
      await wrapContentKey(inboxPk, info, trial);
      await wrapContentKey(recoveryPk, info, trial);
      const capabilityId = toHex(parsed.capabilityId);
      const keys = sha256(concatBytes(linkSecret, inboxPk, recoveryPk));
      const key = `${guest}/${capabilityId}/${toHex(keys)}`;
      await act(() =>
        store.openLink({
          key,
          capabilityId,
          linkSecret,
          inboxPk,
          recoveryPk,
          sessionId: deps.sessionId,
          participantId: deps.participantId,
          openedAtMs: clock.now(),
        }),
      );
      return key;
    },

    disclosure: disclosureOf,

    /**
     * The only way sending starts. `linkKey` is the one the disclosure on
     * screen was shown for, so it binds that link id and both its keys.
     */
    async acceptDisclosure(
      linkKey: string,
      hostName: string,
      textSha256: string,
    ): Promise<void> {
      if (textSha256 !== disclosureOf(hostName).textSha256) {
        throw new Error("that hash is not of the disclosure for this host");
      }
      await act(async () => {
        const link = (await ours()).find((row) => row.key === linkKey);
        if (!link) throw new Error("no such link");
        await store.accept(link.key, { textSha256, atMs: clock.now() });
        /* The browser may ask first: sending does not wait for its answer. */
        void deps.persist().catch(() => false);
      });
    },

    async start(): Promise<void> {
      loop?.stop();
      loop = createLoop(deps, publish, () => snapshot);
      await loop.start();
    },

    stop(): void {
      loop?.stop();
      loop = null;
    },

    /** Waits for running work and never starts any. */
    async whenIdle(): Promise<void> {
      await loop?.whenIdle();
    },

    tryNow(): Promise<void> {
      return act(() => store.requestTryNow(guest));
    },

    /** `attemptId` is the one the row on screen carried. */
    sendAgain(attemptId: string): Promise<void> {
      return act(() => store.requestRestart(guest, attemptId));
    },

    /** Stops sending the take at once. "Withdrawn" waits for the broker. */
    withdraw(takeIndex: number): Promise<void> {
      return act(() => store.withdraw(guest, takeIndex, clock.now()));
    },

    subscribe(listener: () => void): () => void {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },

    getSnapshot: (): InboxSnapshot => snapshot,
  };
}
