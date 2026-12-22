/** One guest's browser and one broker, with a clock the test drives. */

import { sha256 } from "@noble/hashes/sha2.js";
import { IDBFactory } from "fake-indexeddb";
import {
  type AttemptStore,
  createAttemptStore,
} from "../../record/inbox/attemptStore";
import { digestWav } from "../../record/inbox/digest.worker";
import {
  createGuestInbox,
  type GuestInbox,
  type InboxDeps,
} from "../../record/inbox/inbox";
import { disclosureText } from "../../record/inbox/receipt";
import { encodeFragment, toHex } from "../../record/inbox/wire";
import { MemorySink } from "../../record/keeper/store";
import { FakeBroker, type LinkKeys } from "./fakeBroker";
import { FakeClock } from "./fakeClock";
import { bytes, vector } from "./fixtures";
import { PARTICIPANT, SESSION } from "./keeperRig";

const inputs = vector().inputs;
export const INBOX_SK = bytes(inputs.inbox_sk_hex);

export const LINK: LinkKeys = {
  capabilityId: bytes(inputs.capability_id_hex),
  linkSecret: bytes(inputs.link_secret_hex),
  inboxPk: bytes(inputs.inbox_pk_hex),
  recoveryPk: bytes(inputs.recovery_pk_hex),
  sessionId: SESSION,
};

export function fragmentOf(link: LinkKeys): string {
  return encodeFragment(link);
}

export const DISCLOSURE_SHA = toHex(
  sha256(new TextEncoder().encode(disclosureText("Sam"))),
);

export type Flags = {
  online: boolean;
  visible: boolean;
  capturing: boolean;
  hostReachable: boolean;
};

export function createRig() {
  const sink = new MemorySink();
  const factory = new IDBFactory();
  const clock = new FakeClock();
  const broker = new FakeBroker(clock.now);
  broker.register(LINK);
  const flags: Flags = {
    online: true,
    visible: true,
    capturing: false,
    hostReachable: false,
  };
  const wakes: (() => void)[] = [];
  const clients: GuestInbox[] = [];

  const client = (
    overrides: Partial<InboxDeps> = {},
  ): GuestInbox & { store: AttemptStore } => {
    const store = overrides.store ?? createAttemptStore(factory);
    const inbox = createGuestInbox({
      broker,
      store,
      sink,
      digest: digestWav,
      random: (size) => crypto.getRandomValues(new Uint8Array(size)),
      clock,
      jitter: () => 0.5,
      locks: null,
      channel: null,
      sessionId: SESSION,
      participantId: PARTICIPANT,
      online: () => flags.online,
      visible: () => flags.visible,
      capturing: () => flags.capturing,
      hostReachable: () => flags.hostReachable,
      inputDevice: () => "usb-mic_1",
      persist: async () => true,
      wake: {
        subscribe(wake) {
          wakes.push(wake);
          return () => {
            wakes.splice(wakes.indexOf(wake), 1);
          };
        },
      },
      ...overrides,
    });
    clients.push(inbox);
    return Object.assign(inbox, { store });
  };

  /** A started client that has opened the link and accepted the disclosure. */
  const accepted = async (overrides: Partial<InboxDeps> = {}) => {
    const inbox = client(overrides);
    await inbox.openLink(fragmentOf(LINK));
    await inbox.acceptDisclosure(
      toHex(LINK.capabilityId),
      "Sam",
      DISCLOSURE_SHA,
    );
    await inbox.start();
    await inbox.tick();
    return inbox;
  };

  return {
    sink,
    factory,
    clock,
    broker,
    flags,
    wake: () => {
      for (const wake of [...wakes]) wake();
    },
    client,
    accepted,
    stopAll: () => {
      for (const inbox of clients) inbox.stop();
    },
  };
}

export type Rig = ReturnType<typeof createRig>;
