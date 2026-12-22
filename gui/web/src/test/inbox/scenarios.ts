/** Shared setup for the guest inbox client tests. */

import { afterAll, afterEach, beforeAll } from "vitest";
import type { GuestInbox, InboxDeps } from "../../record/inbox/inbox";
import type { LinkKeys } from "./fakeBroker";
import { createFakeChannels } from "./fakeChannel";
import type { FakeLocks } from "./fakeLocks";
import { queue } from "./oneQueue";
import { createRig, DISCLOSURE_SHA, fragmentOf, LINK, type Rig } from "./rig";

/** Builds rigs for a test file and stops their clients after each test. */
export function setupRigs(): () => Rig {
  const made: Rig[] = [];
  beforeAll(() => queue.install());
  afterAll(() => queue.restore());
  afterEach(() => {
    for (const rig of made.splice(0)) rig.stopAll();
    queue.reseed();
  });
  return () => {
    const rig = createRig();
    made.push(rig);
    return rig;
  };
}

/**
 * Holds every put until the test lets it go, so how many are in flight does not
 * depend on how fast parts seal. Returns what was in flight at each rest, and
 * lets the oldest go after each.
 */
export function heldPuts(r: Rig): (first?: () => void) => Promise<number[]> {
  const held: (() => void)[] = [];
  const put = r.broker.put.bind(r.broker);
  r.broker.put = async (url, body) => {
    await new Promise<void>((resolve) => held.push(resolve));
    return put(url, body);
  };
  return async (first) => {
    const inFlight: number[] = [];
    for (;;) {
      await queue.quiet();
      const next = held.shift();
      if (!next) return inFlight;
      inFlight.push(held.length + 1);
      if (inFlight.length === 1) first?.();
      next();
    }
  };
}

export const L2: LinkKeys = {
  ...LINK,
  capabilityId: new Uint8Array(16).fill(5),
  linkSecret: new Uint8Array(32).fill(6),
};

/** The same capability and secret with its two keys changed over. */
export function swapped(link: LinkKeys = LINK): LinkKeys {
  return { ...link, inboxPk: link.recoveryPk, recoveryPk: link.inboxPk };
}

export async function openAndAccept(
  inbox: GuestInbox,
  link: LinkKeys = LINK,
): Promise<void> {
  const key = await inbox.openLink(fragmentOf(link));
  await inbox.acceptDisclosure(key, "Sam", DISCLOSURE_SHA);
}

/** A started client with an accepted link; only the clock moves it on. */
export async function started(r: Rig, overrides: Partial<InboxDeps> = {}) {
  const inbox = r.client(overrides);
  await openAndAccept(inbox);
  await inbox.start();
  await r.settle();
  return inbox;
}

const channels = new WeakMap<Rig, ReturnType<typeof createFakeChannels>>();

/** What two tabs of one browser share. */
export function tabs(r: Rig, locks: FakeLocks | null = null) {
  let channel = channels.get(r);
  if (!channel) {
    channel = createFakeChannels();
    channels.set(r, channel);
  }
  return { locks, channel };
}

export function items(inbox: GuestInbox) {
  return inbox.getSnapshot().items;
}

export function item(inbox: GuestInbox, at = 0) {
  const found = items(inbox)[at];
  if (!found) throw new Error(`no item ${at}`);
  return found;
}

export function attempts(inbox: ReturnType<Rig["client"]>) {
  return inbox.store.all();
}

export function envelope(r: Rig, at = 0): string {
  const found = [...r.broker.envelopes.keys()][at];
  if (!found) throw new Error("nothing reached the broker");
  return found;
}

export function view(r: Rig, at = 0) {
  return r.broker.view(envelope(r, at));
}

export function hexBytes(hex: string): Uint8Array {
  return Uint8Array.from(
    hex.match(/../g)?.map((pair) => Number.parseInt(pair, 16)) ?? [],
  );
}

export function calls(r: Rig, method: string): number {
  return r.broker.log.filter((entry) => entry.method === method).length;
}

/** The first `times` withdrawals are refused, as a busy broker would. */
export function refusedWithdraw(r: Rig, times: number): { calls: number } {
  const seen = { calls: 0 };
  const withdraw = r.broker.withdraw.bind(r.broker);
  r.broker.withdraw = async (auth, takeRef) => {
    seen.calls += 1;
    if (seen.calls > times) return withdraw(auth, takeRef);
    return {
      kind: "refused",
      refused: {
        kind: "refused",
        reason: "presign_unavailable",
        revocation: null,
      },
      snapshot: { attempt: "", state: null, next: { kind: "grant" } },
    };
  };
  return seen;
}

/** Status claims Saved with a proof that does not verify, until restored. */
export function unprovenSaved(r: Rig): () => void {
  const status = r.broker.status.bind(r.broker);
  r.broker.status = async (auth, headers) =>
    (await status(auth, headers)).map((reply) =>
      reply.kind === "unreachable"
        ? reply
        : {
            ...reply,
            snapshot: {
              ...reply.snapshot,
              state: { kind: "saved", savedMac: new Uint8Array(32) },
            },
          },
    );
  return () => {
    r.broker.status = status;
  };
}

/** Send again, as the screen calls it for the row it showed. */
export function sendAgain(
  inbox: GuestInbox,
  row: { attemptId: string | null },
): Promise<void> {
  if (!row.attemptId) throw new Error("that row has no attempt");
  return inbox.sendAgain(row.attemptId);
}
