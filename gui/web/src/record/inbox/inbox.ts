/**
 * The guest inbox client. An action writes what the guest asked for to the
 * store and pokes the loop; it does nothing else. One tab sends at a time, and
 * every tab can read and ask.
 */

import { sha256 } from "@noble/hashes/sha2.js";
import { wrapContentKey } from "./hpke";
import { createLoop, type InboxSnapshot, type Loop } from "./loop";
import type { InboxDeps } from "./ports";
import { disclosureText } from "./receipt";
import type { LinkRecord } from "./records";
import { concatBytes, parseFragment, toHex } from "./wire";

export type { InboxSnapshot } from "./loop";
export type { InboxDeps } from "./ports";
export type { InboxItem } from "./view";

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
    loop?.announce();
    await loop?.poke();
  };

  const ours = async (): Promise<LinkRecord[]> =>
    (await store.links()).filter(
      (link) =>
        link.sessionId === deps.sessionId &&
        link.participantId === deps.participantId,
    );

  return {
    /**
     * Remembers a link, refusing a key nothing can be wrapped to. Nothing is
     * sent under it until it is accepted.
     */
    async openLink(fragment: string): Promise<void> {
      const parsed = parseFragment(fragment);
      const { linkSecret, inboxPk, recoveryPk } = parsed;
      const trial = deps.random(32);
      const info = new Uint8Array(0);
      await wrapContentKey(inboxPk, info, trial);
      await wrapContentKey(recoveryPk, info, trial);
      const capabilityId = toHex(parsed.capabilityId);
      const keys = sha256(concatBytes(linkSecret, inboxPk, recoveryPk));
      await store.openLink({
        key: `${guest}/${capabilityId}/${toHex(keys)}`,
        capabilityId,
        linkSecret,
        inboxPk,
        recoveryPk,
        sessionId: deps.sessionId,
        participantId: deps.participantId,
        openedAtMs: clock.now(),
      });
      await changed();
    },

    disclosure: disclosureOf,

    /** The only way sending starts. It binds the link's id and both keys. */
    async acceptDisclosure(
      capabilityId: string,
      hostName: string,
      textSha256: string,
    ): Promise<void> {
      if (textSha256 !== disclosureOf(hostName).textSha256) {
        throw new Error("that hash is not of the disclosure for this host");
      }
      const [link] = (await ours())
        .filter((row) => row.capabilityId === capabilityId)
        .sort((a, b) => b.openedAtMs - a.openedAtMs);
      if (!link) throw new Error("no such link");
      await store.accept(link.key, { textSha256, atMs: clock.now() });
      await deps.persist().catch(() => false);
      await changed();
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

    async tryNow(): Promise<void> {
      await store.requestTryNow(guest);
      await changed();
    },

    /** `attemptId` is the one the row on screen carried. */
    async sendAgain(attemptId: string): Promise<void> {
      await store.requestRestart(guest, attemptId);
      await changed();
    },

    /** Stops sending the take at once. "Withdrawn" waits for the broker. */
    async withdraw(takeIndex: number): Promise<void> {
      await store.withdraw(guest, takeIndex, clock.now());
      await changed();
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
