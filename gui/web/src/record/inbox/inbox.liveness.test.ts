/** Every reply and every lost file leaves a row true and a timer running. */
import { describe, expect, it } from "vitest";
import { seedKeeper, seedRoomTone, wavOf } from "../../test/inbox/keeperRig";
import type { Rig } from "../../test/inbox/rig";
import {
  calls,
  item,
  items,
  setupRigs,
  started,
} from "../../test/inbox/scenarios";
import { roomToneWavPath } from "../keeper/store";
import { HINT_UNREACHABLE, HINT_WILL_RETRY } from "./receipt";

const rig = setupRigs();
const MINUTE = 60_000;
const HOUR = 60 * MINUTE;
const DAY = 24 * HOUR;

/** Every readable reply claims the broker never reserved the header. */
function hollow(r: Rig): void {
  const intent = r.broker.intent.bind(r.broker);
  const status = r.broker.status.bind(r.broker);
  let replies = 0;
  const emptied = <T extends Awaited<ReturnType<typeof intent>>>(reply: T) =>
    reply.kind === "unreachable" || ++replies > 200
      ? ({ kind: "unreachable", retryAfterMs: null } as const)
      : { ...reply, snapshot: { ...reply.snapshot, state: null } };
  r.broker.intent = async (auth, header) => emptied(await intent(auth, header));
  r.broker.status = async (auth, headers) =>
    (await status(auth, headers)).map(emptied);
}

describe("a reply that makes no progress", () => {
  it("waits for a timer before the same call goes out again", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    hollow(r);
    await started(r);
    expect(calls(r, "intent")).toBe(1);
    await r.run(HOUR);
    expect(calls(r, "intent")).toBeGreaterThan(1);
    expect(calls(r, "intent")).toBeLessThan(30);
  });
});

describe("while the host can be reached", () => {
  it("shows no unfinished upload, so no stale outage or refusal", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    r.broker.offline = true;
    const inbox = await started(r);
    r.broker.offline = false;
    r.set({ hostReachable: true });
    await inbox.tryNow();
    await r.run(6 * HOUR);
    expect(items(inbox)).toEqual([]);
    r.set({ hostReachable: false });
    await r.settle();
    expect(item(inbox).receipt.phase).toBe("waiting_for_host");
  });

  it("tries a waited-out refusal again as soon as the host leaves", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    r.broker.presignRefusal = "over_quota";
    const inbox = await started(r);
    await r.run(HOUR);
    expect(item(inbox).receipt.hint).toMatch(/plan or storage/);
    r.broker.presignRefusal = null;
    r.set({ hostReachable: true });
    await r.settle();
    expect(items(inbox)).toEqual([]);
    r.clock.advance(10_000);
    r.set({ hostReachable: false });
    await r.settle();
    expect(item(inbox).receipt.phase).toBe("waiting_for_host");
  });
});

describe("after Withdraw", () => {
  it("promises nothing about an upload that was stopped", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    r.broker.putAnswer = "failed";
    const inbox = await started(r);
    await r.run(MINUTE);
    expect(item(inbox).receipt.hint).toBe(HINT_WILL_RETRY);
    r.broker.offline = true;
    r.set({ online: false });
    await inbox.withdraw(0);
    await r.run(MINUTE);
    expect(item(inbox)).toMatchObject({
      withdrawPending: true,
      receipt: {
        text: "This upload is not finished",
        hint: "",
        offersRetry: false,
        offersLocalSave: true,
      },
    });
    expect(item(inbox).receipt.hint).not.toBe(HINT_UNREACHABLE);
  });

  it("reaches the broker for a take whose record is damaged", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    r.broker.putAnswer = "failed";
    const inbox = await started(r);
    await damage(r);
    await inbox.withdraw(0);
    await r.run(HOUR);
    expect(calls(r, "withdraw")).toBe(1);
    const left = await raw(r, (store) => store.getAll());
    expect(JSON.stringify(left)).not.toContain('"ck"');
  });
});

function raw(
  r: Rig,
  act: (store: IDBObjectStore) => IDBRequest,
): Promise<Record<string, unknown>[]> {
  return new Promise((resolve, reject) => {
    const open = r.factory.open("sharecut-guest-inbox");
    open.onerror = () => reject(open.error);
    open.onsuccess = () => {
      const tx = open.result.transaction("attempts", "readwrite");
      const request = act(tx.objectStore("attempts"));
      tx.oncomplete = () => {
        open.result.close();
        resolve(request.result);
      };
    };
  });
}

async function damage(r: Rig): Promise<void> {
  const [record] = await raw(r, (store) => store.getAll());
  await raw(r, (store) => store.put({ ...record, checksum: "damaged" }));
}

describe("a file that can no longer be sent keeps no content key", () => {
  it.each(["reclaimed", "deleted"])("when the WAV was %s", async (how) => {
    const r = rig();
    const { wavPath } = await seedKeeper(r.sink);
    r.broker.offline = true;
    const inbox = await started(r);
    if (how === "deleted")
      await r.sink.remove(wavPath.replace(".wav", ".json"));
    await r.sink.remove(wavPath);
    r.filesChanged();
    r.broker.offline = false;
    await r.run(HOUR);
    const [attempt] = await inbox.store.all();
    expect(attempt?.sealing ?? null).toBeNull();
    expect(attempt?.terminalAtMs).not.toBeNull();
  });

  it("and is sent after all if the same WAV comes back", async () => {
    const r = rig();
    const { wavPath, wav } = await seedKeeper(r.sink);
    r.broker.offline = true;
    const inbox = await started(r);
    await r.sink.remove(wavPath);
    r.filesChanged();
    r.broker.offline = false;
    await r.run(HOUR);
    await r.sink.write(wavPath, wav);
    r.filesChanged();
    await r.run(HOUR);
    expect(item(inbox).receipt.phase).toBe("waiting_for_host");
  });
});

describe("re-recorded room tone", () => {
  it("leaves no row offering the audio that was replaced", async () => {
    const r = rig();
    await seedRoomTone(r.sink, 2000);
    const inbox = await started(r);
    await r.run(MINUTE);
    r.broker.host([...r.broker.envelopes.keys()][0] as string, {
      type: "host_refused",
      kind: "bad_digest",
    });
    await r.run(HOUR);
    expect(item(inbox).receipt.offersRetry).toBe(true);
    await r.sink.write(
      roomToneWavPath("sess-1", "p_0a1b2c3d"),
      wavOf(2000, 77),
    );
    r.filesChanged();
    await r.run(HOUR);
    expect(items(inbox).map((row) => row.receipt.phase)).toEqual([
      "waiting_for_host",
    ]);
  });

  it("does not offer a copy of the old take for one the host holds", async () => {
    const r = rig();
    await seedRoomTone(r.sink, 2000);
    const inbox = await started(r);
    await r.sink.write(
      roomToneWavPath("sess-1", "p_0a1b2c3d"),
      wavOf(2000, 77),
    );
    r.filesChanged();
    await r.run(HOUR);
    expect(items(inbox).map((row) => row.receipt.offersLocalSave)).toContain(
      false,
    );
    expect(items(inbox)).toHaveLength(2);
  });
});

describe("pruning", () => {
  it("keeps the withdrawal of a segment that is not recovered yet", async () => {
    const r = rig();
    const spec = { takeIndex: 1, complete: false };
    await seedKeeper(r.sink, spec);
    const first = await started(r);
    await first.withdraw(1);
    first.stop();
    r.clock.advance(31 * DAY);
    const again = await started(r);
    await seedKeeper(r.sink, { takeIndex: 1 });
    r.filesChanged();
    await r.run(HOUR);
    expect(items(again).map((row) => row.receipt.text)).toEqual(["Withdrawn"]);
    expect(calls(r, "intent")).toBe(0);
  });
});

describe("a file whose content is only known by hashing it", () => {
  it("still offers its local copy after Withdraw and a reload", async () => {
    const r = rig();
    await seedRoomTone(r.sink, 2000);
    const first = await started(r);
    await first.withdraw(item(first).takeIndex);
    await r.run(HOUR);
    first.stop();
    const again = await started(r);
    await r.run(HOUR);
    expect(item(again).receipt.offersLocalSave).toBe(true);
  });

  it("does not stop the loop while it is locked", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    const path = roomToneWavPath("sess-1", "p_0a1b2c3d");
    await seedRoomTone(r.sink, 2000);
    const read = r.sink.readBlob.bind(r.sink);
    r.sink.readBlob = (at) =>
      at === path ? Promise.reject(new Error("locked")) : read(at);
    const inbox = await started(r);
    await r.run(HOUR);
    expect(inbox.getSnapshot().blocked).toBe(false);
    expect(item(inbox).receipt.phase).toBe("waiting_for_host");
  });
});
