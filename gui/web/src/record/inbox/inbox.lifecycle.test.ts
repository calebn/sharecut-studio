/** Attempts, links and files over their whole life: renewal, polls, pruning. */

import { sha256 } from "@noble/hashes/sha2.js";
import { forceCloseDatabase, IDBFactory } from "fake-indexeddb";
import { describe, expect, it } from "vitest";
import { FakeLocks } from "../../test/inbox/fakeLocks";
import { seedKeeper } from "../../test/inbox/keeperRig";
import { queue } from "../../test/inbox/oneQueue";
import { fragmentOf, LINK, type Rig } from "../../test/inbox/rig";
import {
  calls,
  envelope,
  hexBytes,
  item,
  items,
  L2,
  openAndAccept,
  sendAgain,
  setupRigs,
  started,
  swapped,
  tabs,
  view,
} from "../../test/inbox/scenarios";
import { createAttemptStore } from "./attemptStore";
import { decodeReply } from "./broker";
import { COPY_SAVED } from "./receipt";
import { concatBytes, PCM_PART_BYTES, toHex } from "./wire";

const rig = setupRigs();
const MINUTE = 60_000;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;
const phases = (inbox: Parameters<typeof items>[0]) =>
  items(inbox).map((found) => found.receipt.phase);

async function damaged(r: Rig) {
  r.broker.host(envelope(r), { type: "host_refused", kind: "bad_digest" });
  await r.run(10 * MINUTE);
}

describe("10: a new link takes over a file the old one cannot send", () => {
  it("when the old link expired before anything was reserved", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    r.clock.advance(169 * HOUR);
    const inbox = await started(r);
    r.broker.register(L2);
    await openAndAccept(inbox, L2);
    await r.run(HOUR);
    expect(phases(inbox)).toEqual(["waiting_for_host"]);
  });

  it("when it expired with the upload half done", async () => {
    const r = rig();
    await seedKeeper(r.sink, { pcmLength: PCM_PART_BYTES * 2 + 10 });
    r.broker.putAnswer = "failed";
    const inbox = await started(r);
    r.clock.advance(169 * HOUR);
    await r.run(20 * MINUTE);
    r.broker.putAnswer = null;
    r.broker.register(L2);
    await openAndAccept(inbox, L2);
    await r.run(HOUR);
    expect(phases(inbox)).toEqual(["waiting_for_host"]);
    expect(calls(r, "withdraw")).toBe(0);
  });
});

describe("11: Send again replaces only the attempt that was on screen", () => {
  it("once, however often and wherever it is pressed", async () => {
    const r = rig();
    await seedKeeper(r.sink, { pcmLength: PCM_PART_BYTES + 10 });
    const locks = new FakeLocks();
    const inbox = await started(r, tabs(r, locks));
    const other = r.client(tabs(r, locks));
    await other.start();
    await damaged(r);
    const stale = item(other);
    let release = () => {};
    const held = new Promise<void>((resolve) => {
      release = resolve;
    });
    const put = r.broker.put.bind(r.broker);
    r.broker.put = async (url, body) => {
      await held;
      return put(url, body);
    };
    await sendAgain(inbox, item(inbox));
    await r.pause();
    expect(item(inbox).receipt.offersRetry).toBe(false);
    await sendAgain(inbox, stale);
    await sendAgain(other, stale);
    await r.pause();
    release();
    await r.run(HOUR);
    expect(r.broker.envelopes.size).toBe(2);
    expect(phases(inbox)).toEqual(["waiting_for_host"]);
  });
});

describe("13 and 14: a closed attempt is still asked about", () => {
  it("learns of a Saved proof that arrives after it expired", async () => {
    const r = rig();
    const { fileSha256, wavPath } = await seedKeeper(r.sink);
    const inbox = await started(r);
    r.clock.advance(15 * DAY);
    await r.run(HOUR);
    r.broker.land(envelope(r), hexBytes(fileSha256));
    await r.run(HOUR);
    expect(item(inbox).receipt.text).toBe(COPY_SAVED);
    expect(await r.sink.read(wavPath)).toBeNull();
  });

  it("offers Send again once the link is renewed", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    const inbox = await started(r);
    r.clock.advance(169 * HOUR);
    await damaged(r);
    r.broker.renew(LINK.capabilityId);
    await r.run(HOUR);
    expect(item(inbox).receipt.offersRetry).toBe(true);
  });

  it("offers Send again under a new link after the old one expired", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    const inbox = await started(r);
    r.clock.advance(169 * HOUR);
    await damaged(r);
    const renewed = { ...LINK, capabilityId: L2.capabilityId };
    r.broker.register(renewed);
    await openAndAccept(inbox, renewed);
    await r.run(HOUR);
    expect(item(inbox).receipt.offersRetry).toBe(true);
    await sendAgain(inbox, item(inbox));
    await r.run(MINUTE);
    expect(r.broker.envelopes.size).toBe(2);
    expect(phases(inbox)).toEqual(["waiting_for_host"]);
  });
});

describe("15: a file the direct route delivered", () => {
  it("shows nothing and sends nothing when it was never reserved", async () => {
    const r = rig();
    const { wavPath } = await seedKeeper(r.sink);
    r.broker.offline = true;
    const inbox = await started(r);
    r.set({ hostReachable: true });
    await r.sink.remove(wavPath);
    r.filesChanged();
    r.broker.offline = false;
    r.set({ hostReachable: false });
    await r.run(HOUR);
    expect(calls(r, "intent")).toBe(0);
    expect(items(inbox)).toEqual([]);
  });

  it("is never called undelivered when it was reserved", async () => {
    const r = rig();
    const { wavPath, fileSha256 } = await seedKeeper(r.sink, {
      pcmLength: PCM_PART_BYTES + 10,
    });
    r.broker.putAnswer = "failed";
    const inbox = await started(r);
    r.set({ hostReachable: true });
    await r.sink.remove(wavPath);
    r.filesChanged();
    r.set({ hostReachable: false });
    r.broker.putAnswer = null;
    await r.run(HOUR);
    for (const found of items(inbox)) {
      expect(found.receipt.text).not.toMatch(/did not reach/);
    }
    r.broker.land(envelope(r), hexBytes(fileSha256));
    await r.run(HOUR);
    expect(item(inbox).receipt.text).toBe(COPY_SAVED);
  });
});

describe("16: pruning", () => {
  it("keeps a recording it could not send, for a later link", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    const inbox = await started(r);
    r.clock.advance(15 * DAY);
    await r.run(HOUR);
    inbox.stop();
    r.clock.advance(31 * DAY);
    const again = r.client();
    r.broker.register(L2);
    await openAndAccept(again, L2);
    await again.start();
    await r.run(HOUR);
    expect(phases(again)).toEqual(["waiting_for_host"]);
  });

  it("keeps a Saved attempt whose file is not yet released", async () => {
    const r = rig();
    const { fileSha256, wavPath } = await seedKeeper(r.sink);
    const inbox = await started(r);
    r.set({ capturing: true });
    r.broker.land(envelope(r), hexBytes(fileSha256));
    await r.run(HOUR);
    inbox.stop();
    r.clock.advance(40 * DAY);
    const again = r.client();
    await again.start();
    await r.settle();
    expect(item(again).receipt.text).toBe(COPY_SAVED);
    r.set({ capturing: false });
    await r.run(HOUR);
    expect(await r.sink.read(wavPath)).toBeNull();
  });
});

describe("17 and 18: links", () => {
  it("opened in another room leave this room's link alone", async () => {
    const r = rig();
    const { fileSha256 } = await seedKeeper(r.sink);
    const inbox = await started(r);
    const other = r.client({ sessionId: "sess-other" });
    r.broker.keysOverride = concatBytes(LINK.inboxPk, LINK.recoveryPk);
    await other.openLink(
      fragmentOf({ ...LINK, linkSecret: new Uint8Array(32).fill(9) }),
    );
    r.broker.keysOverride = null;
    r.broker.land(envelope(r), hexBytes(fileSha256));
    await r.run(HOUR);
    expect(item(inbox).receipt.text).toBe(COPY_SAVED);
  });

  it("with changed keys still wait to be accepted after a reload", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    const inbox = await started(r);
    r.broker.offerKeys(swapped());
    await inbox.openLink(fragmentOf(swapped()));
    inbox.stop();
    const again = r.client();
    await again.start();
    await r.settle();
    expect(again.getSnapshot().needsAcceptance).toMatchObject({
      capabilityId: toHex(LINK.capabilityId),
      keysChanged: true,
    });
    r.clock.advance(1);
    r.broker.offerKeys(LINK);
    await again.openLink(fragmentOf(LINK));
    await r.settle();
    expect(again.getSnapshot().needsAcceptance).toBeNull();
  });
});

describe("19: a late reply", () => {
  it("cannot take a staged attempt back to uploading", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    const inbox = await started(r);
    const status = r.broker.status.bind(r.broker);
    r.broker.status = async (auth, headers) =>
      (await status(auth, headers)).map((reply) =>
        reply.kind === "unreachable"
          ? reply
          : {
              ...reply,
              snapshot: {
                ...reply.snapshot,
                state: {
                  kind: "uploading",
                  parts: [0],
                  manifestStaged: true,
                },
              },
            },
      );
    await r.run(HOUR);
    expect(phases(inbox)).toEqual(["waiting_for_host"]);
  });
});

describe("21: the reply decoder", () => {
  it("caps how long a broker can ask it to wait", () => {
    const reply = decodeReply(
      { kind: "unreachable", retryAfterMs: 10 ** 12 },
      { attempt: "ab".repeat(32), partCount: 1 },
      () => null,
    );
    expect(reply).toEqual({ kind: "unreachable", retryAfterMs: 900_000 });
  });
});

describe("22: a database connection the browser closes", () => {
  it("is opened again", async () => {
    let db: IDBDatabase | null = null;
    const factory = new IDBFactory();
    const spy = {
      open: (name: string, version?: number) => {
        const request = factory.open(name, version);
        request.addEventListener("success", () => {
          db = request.result;
        });
        return request;
      },
    } as unknown as IDBFactory;
    const store = createAttemptStore(spy);
    await store.links();
    forceCloseDatabase(
      db as unknown as Parameters<typeof forceCloseDatabase>[0],
    );
    await queue.quiet();
    await expect(store.links()).resolves.toEqual([]);
  });
});

describe("23: closed while the broker is unreachable", () => {
  it("offers no Send again", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    const inbox = await started(r);
    await damaged(r);
    await seedKeeper(r.sink, { takeIndex: 1, seed: 4 });
    r.broker.offline = true;
    r.set({ online: false });
    r.filesChanged();
    await inbox.tryNow();
    await r.run(MINUTE);
    expect(item(inbox).receipt.offersRetry).toBe(false);
  });
});

describe("30: new keys on the same capability", () => {
  it("send a file whose old keys were retired", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    const inbox = await started(r);
    r.broker.host(envelope(r), {
      type: "key_retired",
      key_id: toHex(sha256(LINK.inboxPk).slice(0, 8)),
    });
    await r.run(10 * MINUTE);
    r.broker.register(swapped());
    await openAndAccept(inbox, swapped());
    await r.run(HOUR);
    expect(r.broker.envelopes.size).toBe(2);
    expect(view(r, 1)).toEqual({ kind: "staged" });
  });
});

describe("stop while something waits for the work", () => {
  it("lets whenIdle resolve", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    let release = () => {};
    let putting = false;
    const held = new Promise<void>((resolve) => {
      release = resolve;
    });
    const inbox = r.client({
      broker: Object.assign(Object.create(r.broker), {
        put: async () => {
          putting = true;
          await held;
          return "failed" as const;
        },
      }),
    });
    await openAndAccept(inbox);
    void inbox.start();
    await r.pause();
    expect(putting).toBe(true);
    const idle = inbox.whenIdle();
    inbox.stop();
    release();
    await idle;
  });
});

describe("a tab that waits and hears nothing", () => {
  it("still catches up with what the sending tab did", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    const locks = new FakeLocks();
    const sender = r.client({ locks });
    await openAndAccept(sender);
    await sender.start();
    await r.run(MINUTE);
    const waiting = r.client({ locks });
    await waiting.start();
    await sender.withdraw(0);
    await r.run(HOUR);
    expect(items(waiting)).toEqual(items(sender));
  });
});
