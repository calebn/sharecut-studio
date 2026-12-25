/** Consent and withdrawal, driven by the clock and user actions only. */

import { describe, expect, it } from "vitest";
import { FakeLocks } from "../../test/inbox/fakeLocks";
import { seedKeeper } from "../../test/inbox/keeperRig";
import { fragmentOf } from "../../test/inbox/rig";
import {
  attempts,
  calls,
  item,
  items,
  openAndAccept,
  refusedWithdraw,
  setupRigs,
  started,
  swapped,
  tabs,
  unprovenSaved,
  view,
} from "../../test/inbox/scenarios";
import { digestWav } from "./digest.worker";
import { COPY_UPLOADING, COPY_WAITING_PICKUP, COPY_WITHDRAWN } from "./receipt";
import { PCM_PART_BYTES } from "./wire";

const rig = setupRigs();
const HOUR = 3_600_000;

function gate(): { wait: Promise<void>; open: () => void } {
  let open = () => {};
  const wait = new Promise<void>((resolve) => {
    open = resolve;
  });
  return { wait, open };
}

describe("accepting and the browser's storage answer", () => {
  it("starts sending while persist() is still unanswered", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    const client = r.client({
      persist: () => new Promise<boolean>(() => {}),
    });
    await client.start();
    let accepted = false;
    void openAndAccept(client).then(() => {
      accepted = true;
    });
    await r.settle();
    expect(accepted).toBe(true);
    expect(view(r)).toEqual({ kind: "staged" });
  });
});

describe("1: a withdrawal stays in its own room", () => {
  it.each([
    ["session", { sessionId: "sess-other" }],
    ["participant", { participantId: "p_ffffffff" }],
  ])("does not reach another %s", async (_name, other) => {
    const r = rig();
    await seedKeeper(r.sink);
    const first = await started(r);
    first.stop();
    const elsewhere = r.client(other);
    await elsewhere.start();
    await elsewhere.withdraw(0);
    await r.run(HOUR);
    elsewhere.stop();
    const back = r.client();
    await back.start();
    await r.run(HOUR);
    expect(view(r)).toEqual({ kind: "staged" });
    expect(item(back).withdrawPending).toBe(false);
  });
});

describe("2: a withdrawal made while a file is hashed", () => {
  it.each(["the same tab", "another tab"])("holds from %s", async (from) => {
    const r = rig();
    await seedKeeper(r.sink);
    const hashing = gate();
    let hashingNow = false;
    const inbox = r.client({
      ...tabs(r, new FakeLocks()),
      digest: async (blob) => {
        hashingNow = true;
        await hashing.wait;
        return digestWav(blob);
      },
    });
    await openAndAccept(inbox);
    void inbox.start();
    await r.pause();
    expect(hashingNow).toBe(true);
    let actor = inbox;
    if (from === "another tab") {
      actor = r.client(tabs(r));
      await actor.start();
    }
    await actor.withdraw(0);
    await r.pause();
    hashing.open();
    await r.run(HOUR);
    expect(r.broker.envelopes.size).toBe(0);
    expect(r.broker.log.map((entry) => entry.method)).not.toContain("put");
  });
});

describe("3: a withdrawal does not wait behind uploads", () => {
  it("is sent before the next part starts", async () => {
    const r = rig();
    await seedKeeper(r.sink, { takeIndex: 0 });
    const inbox = await started(r);
    await seedKeeper(r.sink, { takeIndex: 1, seed: 9 });
    await seedKeeper(r.sink, { takeIndex: 2, seed: 10 });
    const held = gate();
    const marks: string[] = [];
    const put = r.broker.put.bind(r.broker);
    r.broker.put = async (url, body) => {
      marks.push("put");
      await held.wait;
      return put(url, body);
    };
    const withdraw = r.broker.withdraw.bind(r.broker);
    r.broker.withdraw = async (auth, takeRef) => {
      marks.push("withdraw");
      return withdraw(auth, takeRef);
    };
    r.filesChanged();
    void inbox.tryNow();
    await r.pause();
    expect(marks.length).toBeGreaterThan(0);
    void inbox.withdraw(0);
    await r.pause();
    expect(marks).toContain("withdraw");
    expect(marks).toEqual(["put", "withdraw"]);
    held.open();
    await r.run(HOUR);
  });
});

describe("4: a withdrawal is asked until it is confirmed", () => {
  it.each([true, false])("after a refusal, visible %s", async (visible) => {
    const r = rig();
    r.set({ visible });
    await seedKeeper(r.sink);
    const inbox = await started(r);
    const seen = refusedWithdraw(r, 1);
    await inbox.withdraw(0);
    await r.run(HOUR);
    expect(seen.calls).toBeGreaterThan(1);
    expect(view(r)).toMatchObject({ kind: "closed", cause: "withdrawn" });
    expect(item(inbox).withdrawPending).toBe(false);
  });

  it("after an ok that left the envelope staged", async () => {
    const r = rig();
    r.set({ visible: false });
    await seedKeeper(r.sink);
    const inbox = await started(r);
    const withdraw = r.broker.withdraw.bind(r.broker);
    let asked = 0;
    r.broker.withdraw = async (auth, takeRef) => {
      asked += 1;
      if (asked > 1) return withdraw(auth, takeRef);
      return {
        kind: "ok",
        value: null,
        snapshot: { attempt: "", state: null, next: { kind: "grant" } },
      };
    };
    await inbox.withdraw(0);
    await r.run(HOUR);
    expect(view(r)).toMatchObject({ kind: "closed", cause: "withdrawn" });
  });
});

describe("5: an unproven Saved is not the end", () => {
  it("is polled again and can still be withdrawn", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    const inbox = await started(r);
    const restore = unprovenSaved(r);
    await r.run(HOUR);
    expect(item(inbox).receipt.text).toBe(COPY_WAITING_PICKUP);
    restore();
    await inbox.withdraw(0);
    await r.run(HOUR);
    expect(view(r)).toMatchObject({ kind: "closed", cause: "withdrawn" });
    expect(item(inbox).receipt.text).toBe(COPY_WITHDRAWN);
  });
});

describe("6: accepting a changed link keeps a withdrawal", () => {
  it("sends no later segment of the withdrawn take", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    const inbox = await started(r);
    r.broker.offerKeys(swapped());
    await inbox.openLink(fragmentOf(swapped()));
    await inbox.withdraw(0);
    await openAndAccept(inbox, swapped());
    const intents = calls(r, "intent");
    await seedKeeper(r.sink, { segmentIndex: 1, seed: 3 });
    r.filesChanged();
    await inbox.tryNow();
    await r.run(HOUR);
    expect(calls(r, "intent")).toBe(intents);
  });
});

describe("32 and 33: what a withdrawal leaves behind", () => {
  it("drops the content key at once, broker unreachable", async () => {
    const r = rig();
    await seedKeeper(r.sink, { pcmLength: PCM_PART_BYTES + 10 });
    r.broker.putAnswer = "failed";
    const inbox = await started(r);
    r.broker.offline = true;
    await inbox.withdraw(0);
    const stored = await attempts(inbox);
    expect(stored.map((attempt) => attempt.sealing)).toEqual([null]);
  });

  it("is remembered as confirmed after a reload and in a waiting tab", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    r.broker.offline = true;
    const locks = new FakeLocks();
    const shared = tabs(r, locks);
    const one = await started(r, shared);
    await one.withdraw(0);
    r.broker.offline = false;
    const two = r.client(tabs(r, locks));
    await two.start();
    await r.run(HOUR);
    expect(item(one).receipt.text).toBe(COPY_WITHDRAWN);
    expect(item(two).withdrawPending).toBe(false);
    one.stop();
    two.stop();
    const again = r.client();
    await again.start();
    await r.settle();
    expect(item(again).withdrawPending).toBe(false);
    expect(items(again)).toHaveLength(1);
    expect(item(again).receipt.text).not.toBe(COPY_UPLOADING);
  });
});

describe("a withdrawal made before anything of the take is on this device", () => {
  it("still holds after a restart, when a segment appears", async () => {
    const r = rig();
    const first = await started(r);
    await first.withdraw(0);
    first.stop();
    const back = r.client();
    await back.start();
    await r.run(HOUR);
    await seedKeeper(r.sink);
    r.filesChanged();
    await r.run(HOUR);
    expect(await attempts(back)).toEqual([]);
    expect(r.broker.envelopes.size).toBe(0);
  });
});

describe("another guest of the same browser", () => {
  it("does not forget this one's withdrawal when it tidies up", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    const first = r.client();
    await first.start();
    await first.withdraw(0);
    first.stop();
    r.clock.advance(40 * 24 * HOUR);
    const other = r.client({ participantId: "p_ffffffff" });
    await other.start();
    await r.run(HOUR);
    other.stop();
    const back = await started(r);
    await r.run(HOUR);
    expect(await attempts(back)).toEqual([]);
    expect(r.broker.envelopes.size).toBe(0);
  });
});

describe("a take withdrawn before the broker had reserved anything", () => {
  it("reads Withdrawn, before and after a reload", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    r.clock.advance(169 * HOUR);
    const inbox = await started(r);
    await r.run(HOUR);
    await inbox.withdraw(0);
    await r.run(HOUR);
    expect(item(inbox).receipt.text).toBe(COPY_WITHDRAWN);
    inbox.stop();
    const back = r.client();
    await back.start();
    await r.run(HOUR);
    expect(item(back).receipt.text).toBe(COPY_WITHDRAWN);
  });
});

describe("without locks or a channel, another tab withdraws", () => {
  it("puts nothing that it had not already started", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    const other = r.client();
    const inbox = r.client({
      broker: Object.assign(Object.create(r.broker), {
        presign: async (...args: Parameters<typeof r.broker.presign>) => {
          const url = await r.broker.presign(...args);
          await other.withdraw(0);
          return url;
        },
      }),
    });
    await openAndAccept(inbox);
    await inbox.start();
    await r.run(HOUR);
    expect(calls(r, "put")).toBe(0);
  });
});
