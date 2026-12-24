/** A hold (the host is back, or the guest paused) stops the running upload. */
import { describe, expect, it } from "vitest";
import { FakeLocks } from "../../test/inbox/fakeLocks";
import { seedKeeper } from "../../test/inbox/keeperRig";
import type { Rig } from "../../test/inbox/rig";
import {
  calls,
  item,
  openAndAccept,
  setupRigs,
  tabs,
  view,
} from "../../test/inbox/scenarios";
import { StoreBlockedError } from "./attemptStore";
import type { InboxBroker } from "./broker";
import { HINT_UNREACHABLE } from "./receipt";
import type { Signal } from "./schedule";
import { PCM_PART_BYTES } from "./wire";

const rig = setupRigs();
const HOUR = 3_600_000;

function own(value: boolean) {
  const heard = new Set<() => void>();
  const signal: Signal = {
    get: () => value,
    subscribe(changed) {
      heard.add(changed);
      return () => heard.delete(changed);
    },
  };
  const set = (next: boolean) => {
    value = next;
    for (const changed of heard) changed();
  };
  return { signal, set };
}

/**
 * The first call of `method` waits until it is aborted, then answers as the
 * browser adapter does for a request that was cut off.
 */
function hanging(r: Rig, method: "put" | "presign" | "complete") {
  const seen = { started: 0, aborted: 0 };
  const broker: InboxBroker = r.broker;
  const real = (
    broker[method] as (...args: unknown[]) => Promise<unknown>
  ).bind(broker);
  let held = true;
  const call = async (...args: unknown[]) => {
    if (!held) return real(...args);
    seen.started += 1;
    const signal = args.at(-1) as AbortSignal;
    await new Promise<void>((resolve) => {
      if (signal.aborted) resolve();
      signal.addEventListener("abort", () => resolve(), { once: true });
    });
    seen.aborted += 1;
    return method === "put"
      ? "failed"
      : { kind: "unreachable", retryAfterMs: null };
  };
  Object.assign(broker, { [method]: call });
  return {
    seen,
    release: () => {
      held = false;
    },
  };
}

describe.each(["put", "presign", "complete"] as const)(
  "a hold while %s is in flight",
  (method) => {
    it("aborts it, starts nothing and does not read as an outage", async () => {
      const r = rig();
      await seedKeeper(r.sink, { pcmLength: PCM_PART_BYTES * 3 + 10 });
      const hang = hanging(r, method);
      const inbox = r.client();
      await openAndAccept(inbox);
      await inbox.start();
      await r.pause();
      expect(hang.seen.started).toBeGreaterThan(0);
      expect(hang.seen.aborted).toBe(0);
      r.set({ hostReachable: true });
      await r.settle();
      expect(hang.seen.aborted).toBe(hang.seen.started);
      const made = r.broker.log.filter((call) => call.method !== "status");
      await r.run(HOUR);
      expect(r.broker.log.filter((call) => call.method !== "status")).toEqual(
        made,
      );
      hang.release();
      r.set({ hostReachable: false });
      await r.settle();
      expect(
        inbox.getSnapshot().items.map((row) => row.receipt.hint),
      ).not.toContain(HINT_UNREACHABLE);
      await r.run(HOUR);
      expect(view(r)).toEqual({ kind: "staged" });
    });
  },
);

describe("a hold while the database cannot be read", () => {
  it.each(["its own", "another tab's"])("aborts on %s hold", async (whose) => {
    const r = rig();
    await seedKeeper(r.sink, { pcmLength: PCM_PART_BYTES * 3 + 10 });
    const locks = new FakeLocks();
    const hang = hanging(r, "put");
    const sender = r.client(tabs(r, locks));
    await openAndAccept(sender);
    await sender.start();
    await r.pause();
    const reachable = own(false);
    const other = r.client({
      ...tabs(r, locks),
      hostReachable: reachable.signal,
    });
    await other.start();
    await r.pause();
    expect(hang.seen.started).toBe(3);
    sender.store.links = () => Promise.reject(new StoreBlockedError());
    if (whose === "its own") r.set({ hostReachable: true });
    else reachable.set(true);
    await r.settle();
    expect(hang.seen.aborted).toBe(3);
  });
});

describe("who is holding", () => {
  it("names no other tab once the database cannot be read", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    const locks = new FakeLocks();
    const other = r.client({
      ...tabs(r, locks),
      hostReachable: own(true).signal,
    });
    await other.start();
    await r.settle();
    const client = r.client(tabs(r, locks));
    await openAndAccept(client);
    await client.start();
    await r.settle();
    expect(client.getSnapshot().heldElsewhere).toBe(true);
    client.store.links = () => Promise.reject(new StoreBlockedError());
    await client.tryNow();
    await r.settle();
    expect(client.getSnapshot()).toMatchObject({
      blocked: true,
      heldElsewhere: false,
    });
  });

  it.each([
    ["no lock API", null],
    ["locks", new FakeLocks()],
  ])(
    "never another tab when the only one lets go mid-pass (%s)",
    async (_, locks) => {
      const r = rig();
      await seedKeeper(r.sink);
      const reachable = own(true);
      const client = r.client({
        ...tabs(r, locks),
        hostReachable: reachable.signal,
      });
      await openAndAccept(client);
      const blamed: boolean[] = [];
      client.subscribe(() => blamed.push(client.getSnapshot().heldElsewhere));
      await client.start();
      await r.settle();
      /* The flag flips once the pass has read the page, before it reports. */
      const links = client.store.links.bind(client.store);
      client.store.links = () => {
        client.store.links = links;
        reachable.set(false);
        return links();
      };
      await client.tryNow();
      await r.settle();
      expect(blamed.length).toBeGreaterThan(0);
      expect(blamed).not.toContain(true);
    },
  );
});

describe("a hold in another tab", () => {
  it("aborts the sending tab's upload and leaves it the lease", async () => {
    const r = rig();
    await seedKeeper(r.sink, { pcmLength: PCM_PART_BYTES * 3 + 10 });
    const locks = new FakeLocks();
    const hang = hanging(r, "put");
    const sender = r.client(tabs(r, locks));
    await openAndAccept(sender);
    await sender.start();
    await r.pause();
    const reachable = own(false);
    const other = r.client({
      ...tabs(r, locks),
      hostReachable: reachable.signal,
    });
    await other.start();
    await r.pause();
    expect(hang.seen.started).toBe(3);
    reachable.set(true);
    await r.settle();
    expect(hang.seen.aborted).toBe(3);
    expect(sender.getSnapshot().leader).toBe(true);
    expect(other.getSnapshot().leader).toBe(false);
    const puts = calls(r, "presign");
    await r.run(HOUR);
    expect(calls(r, "presign")).toBe(puts);
    hang.release();
    reachable.set(false);
    await r.settle();
    expect(item(sender).receipt.hint).not.toBe(HINT_UNREACHABLE);
    await r.run(HOUR);
    expect(view(r)).toEqual({ kind: "staged" });
  });
});
