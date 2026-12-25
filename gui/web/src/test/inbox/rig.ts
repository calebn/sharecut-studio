/** One guest's browser and one broker, with a clock the test drives. */

import { sha256 } from "@noble/hashes/sha2.js";
import { IDBFactory } from "fake-indexeddb";
import vectorFile from "../../../../../tests/fixtures/guest_inbox/suite2_vector.json";
import {
  type AttemptStore,
  createAttemptStore,
} from "../../record/inbox/attemptStore";
import { digestWav } from "../../record/inbox/digest.worker";
import { createGuestInbox, type GuestInbox } from "../../record/inbox/inbox";
import type { InboxDeps } from "../../record/inbox/ports";
import { browserChannel } from "../../record/inbox/ports";
import { disclosureText } from "../../record/inbox/receipt";
import type { Signal } from "../../record/inbox/schedule";
import {
  encodeFragment,
  fromHex,
  toHex,
  XWING_PK_LEN,
} from "../../record/inbox/wire";
import { MemorySink } from "../../record/keeper/store";
import { FakeBroker, type LinkKeys } from "./fakeBroker";
import { FakeClock } from "./fakeClock";
import { PARTICIPANT, SESSION } from "./keeperRig";
import { queue } from "./oneQueue";

const { inputs } = vectorFile;
const bytes = fromHex;
const keys = bytes(vectorFile.public_keys_hex);
/** The golden inbox key's X-Wing seed. */
export const INBOX_SK = bytes(inputs.inbox_sk_hex);

/** The golden link: its capability and secret under the golden X-Wing keys. */
export const LINK: LinkKeys = {
  capabilityId: bytes(inputs.capability_id_hex),
  linkSecret: bytes(inputs.link_secret_hex),
  inboxPk: keys.slice(0, XWING_PK_LEN),
  recoveryPk: keys.slice(XWING_PK_LEN),
  sessionId: SESSION,
};

/** The version 2 fragment that pins this link's keys. */
export function fragmentOf(link: LinkKeys): string {
  return encodeFragment({
    linkSecret: link.linkSecret,
    capabilityId: link.capabilityId,
    inboxPkSha256: sha256(link.inboxPk),
    recoveryPkSha256: sha256(link.recoveryPk),
  });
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
  const clients: GuestInbox[] = [];
  const heard = new Set<{ flag: keyof Flags; run: () => void }>();
  const files = new Set<() => void>();
  const notify = (flag: keyof Flags) => {
    for (const entry of [...heard]) if (entry.flag === flag) entry.run();
  };
  const listen = (set: Set<() => void>, run: () => void): (() => void) => {
    set.add(run);
    return () => {
      set.delete(run);
    };
  };
  const signal = (flag: keyof Flags): Signal => ({
    get: () => flags[flag],
    subscribe(run) {
      const entry = { flag, run };
      heard.add(entry);
      return () => {
        heard.delete(entry);
      };
    },
  });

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
      online: signal("online"),
      visible: signal("visible"),
      capturing: signal("capturing"),
      hostReachable: signal("hostReachable"),
      filesChanged: { subscribe: (run) => listen(files, run) },
      inputDevice: () => "usb-mic_1",
      persist: async () => true,
      ...overrides,
    });
    clients.push(inbox);
    return Object.assign(inbox, { store });
  };

  const fingerprint = () =>
    `${broker.log.length}|${clock.pending().join()}|${JSON.stringify(
      clients.map((inbox) => inbox.getSnapshot()),
    )}`;

  /** Waits for work already started, and starts none. */
  const settle = async (): Promise<void> => {
    let last = "";
    for (let still = 0; still < 2; ) {
      await Promise.all(clients.map((inbox) => inbox.whenIdle()));
      if (queue.installed()) await queue.quiet();
      else await new Promise((resolve) => setTimeout(resolve, 0));
      const now = fingerprint();
      still = now === last ? still + 1 : 0;
      last = now;
    }
  };

  /** Lets work get on until only what a test holds back is left. */
  const pause = (): Promise<void> =>
    queue.installed()
      ? queue.quiet()
      : new Promise((resolve) => setTimeout(resolve, 40));

  /** Moves the clock, one timer at a time, waiting for each one's work. */
  const run = async (ms: number): Promise<void> => {
    const end = clock.now() + ms;
    await settle();
    for (;;) {
      const next = clock.nextAt();
      if (next === null || next > end) break;
      clock.advance(Math.max(0, next - clock.now()));
      await settle();
    }
    clock.advance(end - clock.now());
    await settle();
  };

  return {
    settle,
    pause,
    run,
    browserChannel: (name: string): Partial<InboxDeps> => ({
      channel: browserChannel(name),
    }),
    /** Changes what the page knows and tells the clients that listen. */
    set: (changes: Partial<Flags>) => {
      Object.assign(flags, changes);
      for (const flag of Object.keys(changes)) notify(flag as keyof Flags);
    },
    filesChanged: () => {
      for (const run of [...files]) run();
    },
    sink,
    factory,
    clock,
    broker,
    flags,
    /** The page came back to the front, or the network did. */
    wake: () => {
      notify("online");
      notify("visible");
    },
    client,
    stopAll: () => {
      for (const inbox of clients) inbox.stop();
    },
  };
}

export type Rig = ReturnType<typeof createRig>;
