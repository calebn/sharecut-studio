/**
 * Timers, wakes, silence and what is on screen, driven by the clock and user
 * actions only.
 */

import { describe, expect, it } from "vitest";
import { FakeLocks } from "../../test/inbox/fakeLocks";
import { seedKeeper } from "../../test/inbox/keeperRig";
import { fragmentOf, LINK } from "../../test/inbox/rig";
import {
  calls,
  heldPuts,
  item,
  items,
  openAndAccept,
  setupRigs,
  started,
  tabs,
  view,
} from "../../test/inbox/scenarios";
import { keeperMetaPath } from "../keeper/store";
import { createAttemptStore } from "./attemptStore";
import { InboxKeysUnavailableError } from "./inbox";
import {
  COPY_PAUSED,
  COPY_UPLOADING,
  HINT_UNREACHABLE,
  HINT_WILL_RETRY,
} from "./receipt";
import { concatBytes, PCM_PART_BYTES, toHex, XWING_PK_LEN } from "./wire";

const rig = setupRigs();
const MINUTE = 60_000;
const HOUR = 60 * MINUTE;
const phases = (inbox: Parameters<typeof items>[0]) =>
  items(inbox).map((found) => found.receipt.phase);

describe("7: an overdue retry still runs", () => {
  it("with no jitter at all", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    r.broker.putAnswer = "failed";
    const inbox = await started(r, { jitter: () => 0 });
    r.broker.putAnswer = null;
    await r.run(HOUR);
    expect(phases(inbox)).toEqual(["waiting_for_host"]);
  });

  it("when another upload outlasted the backoff, page hidden", async () => {
    const r = rig();
    r.set({ visible: false });
    await seedKeeper(r.sink, { takeIndex: 0 });
    await seedKeeper(r.sink, { takeIndex: 1, seed: 9 });
    const put = r.broker.put.bind(r.broker);
    let puts = 0;
    r.broker.put = async (url, body) => {
      puts += 1;
      if (puts === 1) return "failed";
      r.clock.jump(5000);
      return put(url, body);
    };
    const inbox = await started(r);
    await r.run(HOUR);
    expect(phases(inbox)).toEqual(["waiting_for_host", "waiting_for_host"]);
  });

  it("when reading the store took longer than the backoff", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    const put = r.broker.put.bind(r.broker);
    let puts = 0;
    r.broker.put = async (url, body) => {
      puts += 1;
      return puts === 1 ? "failed" : put(url, body);
    };
    const store = createAttemptStore(r.factory);
    const all = store.all.bind(store);
    store.all = async () => {
      r.clock.jump(6);
      return all();
    };
    const inbox = await started(r, { store, jitter: () => 0.005 });
    await r.run(HOUR);
    expect(phases(inbox)).toEqual(["waiting_for_host"]);
  });
});

describe("8: work resumes without being asked", () => {
  it("on acceptance", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    const inbox = r.client();
    await inbox.start();
    await openAndAccept(inbox);
    await r.run(MINUTE);
    expect(phases(inbox)).toEqual(["waiting_for_host"]);
  });

  it("when the host stops being reachable", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    r.set({ hostReachable: true });
    const inbox = await started(r);
    r.set({ hostReachable: false });
    await r.run(HOUR);
    expect(phases(inbox)).toEqual(["waiting_for_host"]);
  });

  it("when capture ends, to release a proven file", async () => {
    const r = rig();
    const { wavPath, fileSha256 } = await seedKeeper(r.sink);
    await started(r);
    r.set({ capturing: true });
    const [attempt] = [...r.broker.envelopes.keys()];
    r.broker.land(attempt as string, hex(fileSha256));
    await r.run(HOUR);
    expect(await r.sink.read(wavPath)).not.toBeNull();
    r.set({ capturing: false });
    await r.run(MINUTE);
    expect(await r.sink.read(wavPath)).toBeNull();
  });

  it("when a new segment is finished", async () => {
    const r = rig();
    r.set({ visible: false });
    await seedKeeper(r.sink);
    const inbox = await started(r);
    await seedKeeper(r.sink, { takeIndex: 1, seed: 7 });
    r.filesChanged();
    await r.run(MINUTE);
    expect(phases(inbox)).toEqual(["waiting_for_host", "waiting_for_host"]);
  });
});

function hex(text: string): Uint8Array {
  return Uint8Array.from(
    text.match(/../g)?.map((pair) => Number.parseInt(pair, 16)) ?? [],
  );
}

describe("9: one bad file or key stops nothing else", () => {
  it("a locked file does not hold back the others or a withdrawal", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    const inbox = await started(r);
    const bad = await seedKeeper(r.sink, { takeIndex: 1, seed: 4 });
    await seedKeeper(r.sink, { takeIndex: 2, seed: 5 });
    const locked = () => {
      throw new DOMException("locked", "NoModificationAllowedError");
    };
    const readBlob = r.sink.readBlob.bind(r.sink);
    const read = r.sink.read.bind(r.sink);
    r.sink.readBlob = async (path) =>
      path === bad.wavPath ? locked() : readBlob(path);
    r.sink.read = async (path) =>
      path === bad.wavPath ? locked() : read(path);
    await inbox.withdraw(0);
    r.filesChanged();
    await inbox.tryNow();
    await r.run(HOUR);
    expect(view(r)).toMatchObject({ kind: "closed", cause: "withdrawn" });
    expect(view(r, 1)).toEqual({ kind: "staged" });
    expect(inbox.getSnapshot().blocked).toBe(false);
  });

  it("a key that cannot be wrapped to is refused when the link opens", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    const inbox = await started(r);
    const bad = {
      ...LINK,
      capabilityId: new Uint8Array(16).fill(5),
      inboxPk: new Uint8Array(XWING_PK_LEN),
    };
    r.broker.keysOverride = concatBytes(bad.inboxPk, bad.recoveryPk);
    const refused = await inbox.openLink(fragmentOf(bad)).catch((e) => e);
    expect(refused).toBeInstanceOf(Error);
    expect(refused).not.toBeInstanceOf(InboxKeysUnavailableError);
    expect(refused).not.toMatchObject({ code: "inbox_key_pin_mismatch" });
    expect(await inbox.store.links()).toHaveLength(1);
  });
});

describe("12: the screen follows an upload", () => {
  it("shows the item and its rising bytes while parts are in flight", async () => {
    const r = rig();
    await seedKeeper(r.sink, { pcmLength: PCM_PART_BYTES * 4 + 10 });
    let release = () => {};
    const held = new Promise<void>((resolve) => {
      release = resolve;
    });
    const put = r.broker.put.bind(r.broker);
    let puts = 0;
    r.broker.put = async (url, body) => {
      puts += 1;
      if (puts > 2) await held;
      return put(url, body);
    };
    const inbox = r.client();
    await openAndAccept(inbox);
    void inbox.start();
    await r.pause();
    expect(puts).toBeGreaterThan(2);
    expect(item(inbox).receipt.bytesStaged).toBe(PCM_PART_BYTES * 2);
    expect(item(inbox).receipt.text).toBe(COPY_UPLOADING);
    expect(inbox.getSnapshot().needsAcceptance).toBeNull();
    release();
    await r.run(MINUTE);
  });
});

describe("20: one reply that cannot be read", () => {
  it("does not starve the other items", async () => {
    const r = rig();
    await seedKeeper(r.sink, { takeIndex: 0 });
    await seedKeeper(r.sink, { takeIndex: 1, seed: 9 });
    unreadableFirst(r);
    const inbox = await started(r);
    await r.run(20 * MINUTE);
    expect(phases(inbox).at(-1)).toBe("waiting_for_host");
  });

  it("in a mixed batch does not loop", async () => {
    const r = rig();
    await seedKeeper(r.sink, { takeIndex: 0 });
    await seedKeeper(r.sink, { takeIndex: 1, seed: 9 });
    await started(r);
    unreadableFirst(r);
    const before = calls(r, "status");
    await r.run(3 * MINUTE);
    expect(calls(r, "status") - before).toBeLessThan(20);
  });
});

function unreadableFirst(r: ReturnType<typeof rig>): void {
  const status = r.broker.status.bind(r.broker);
  let first: string | null = null;
  r.broker.status = async (auth, headers) => {
    first ??= toHex(headers[0] as Uint8Array);
    const replies = await status(auth, headers);
    return replies.map((reply, at) =>
      toHex(headers[at] as Uint8Array) === first
        ? ({ kind: "unreachable", retryAfterMs: null } as const)
        : reply,
    );
  };
}

describe("21: deadlines survive strange clocks and replies", () => {
  it("a clock moved back a year does not stall the retry", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    r.broker.presignRefusal = "presign_unavailable";
    await started(r);
    r.clock.jumpWall(-365 * 24 * HOUR);
    await r.run(1000);
    expect(r.clock.pending()[0]).toBeLessThanOrEqual(15 * MINUTE);
    r.broker.presignRefusal = null;
    await r.run(HOUR);
    expect(view(r)).toEqual({ kind: "staged" });
  });
});

describe("24: Try now in a waiting tab", () => {
  it("reaches the sending tab", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    r.broker.presignRefusal = "part_invalid";
    const locks = new FakeLocks();
    await started(r, tabs(r, locks));
    const two = r.client(tabs(r, locks));
    await two.start();
    await r.settle();
    r.broker.presignRefusal = null;
    await two.tryNow();
    await r.run(MINUTE);
    expect(phases(two)).toEqual(["waiting_for_host"]);
  });
});

describe("25: a wake inside the five second gap", () => {
  it("runs at the end of the gap", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    r.broker.offline = true;
    r.set({ visible: false });
    await started(r, { jitter: () => 0.99 });
    await r.run(10 * MINUTE);
    r.wake();
    await r.settle();
    r.broker.offline = false;
    await r.run(1000);
    r.wake();
    await r.run(6000);
    expect(r.broker.envelopes.size).toBe(1);
  });
});

describe("26: capture that starts during an upload", () => {
  it("lowers the parts in flight to one", async () => {
    const r = rig();
    await seedKeeper(r.sink, { pcmLength: PCM_PART_BYTES * 8 });
    const released = heldPuts(r);
    const inbox = r.client();
    await openAndAccept(inbox);
    void inbox.start();
    /* Three are in flight when capture starts; none joins the last two. */
    const inFlight = await released(() => r.set({ capturing: true }));
    expect(inFlight).toEqual([3, 2, 1, 1, 1, 1, 1, 1, 1]);
  });
});

describe("27 to 29: the client's own lifetime and screen", () => {
  it("starts again after a stop", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    const inbox = await started(r, r.browserChannel("restart"));
    inbox.stop();
    await seedKeeper(r.sink, { takeIndex: 1, seed: 8 });
    await inbox.start();
    await r.run(MINUTE);
    expect(inbox.getSnapshot().blocked).toBe(false);
    expect(phases(inbox)).toEqual(["waiting_for_host", "waiting_for_host"]);
  });

  it("outlives a listener that throws", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    const inbox = r.client();
    await openAndAccept(inbox);
    inbox.subscribe(() => {
      throw new Error("a screen");
    });
    await inbox.start().catch(() => undefined);
    await r.run(MINUTE);
    await seedKeeper(r.sink, { takeIndex: 1, seed: 8 });
    r.filesChanged();
    await r.run(MINUTE);
    expect(phases(inbox)).toEqual(["waiting_for_host", "waiting_for_host"]);
  });

  it("offers no save of a missing copy while the database is blocked", async () => {
    const r = rig();
    const { wavPath } = await seedKeeper(r.sink);
    r.broker.presignRefusal = "presign_unavailable";
    const inbox = await started(r);
    await r.sink.remove(wavPath);
    await r.sink.remove(keeperMetaPath(wavPath));
    r.filesChanged();
    await r.run(2 * MINUTE);
    expect(item(inbox).receipt.offersLocalSave).toBe(false);
    inbox.store.links = async () => {
      throw new Error("quota");
    };
    await r.run(20 * MINUTE);
    expect(inbox.getSnapshot().blocked).toBe(true);
    expect(item(inbox).receipt.offersLocalSave).toBe(false);
  });
});

describe("31: a bucket that stores nothing", () => {
  it("reads retrying after ten seconds", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    r.broker.putAnswer = "failed";
    const inbox = await started(r);
    await r.run(11_000);
    expect(item(inbox).receipt.hint).toBe(HINT_WILL_RETRY);
  });
});

describe("34: a file that cannot be sent", () => {
  it("is hashed once however often the client wakes", async () => {
    const r = rig();
    const { wavPath, wav } = await seedKeeper(r.sink);
    const changed = wav.slice();
    changed[50] = (changed[50] ?? 0) ^ 1;
    await r.sink.write(wavPath, changed);
    let digests = 0;
    const { digestWav } = await import("./digest.worker");
    const inbox = await started(r, {
      digest: (blob) => {
        digests += 1;
        return digestWav(blob);
      },
    });
    for (let poll = 0; poll < 20; poll += 1) {
      await inbox.tryNow();
      await r.run(10_000);
    }
    expect(digests).toBe(1);
    expect(items(inbox)).toHaveLength(1);
  });
});

describe("35: going offline", () => {
  it("reads paused at once, before any call has failed", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    r.broker.presignRefusal = "presign_unavailable";
    const inbox = await started(r);
    r.set({ online: false });
    await r.settle();
    expect(item(inbox).receipt).toMatchObject({
      text: COPY_PAUSED,
      hint: HINT_UNREACHABLE,
    });
  });
});

describe("withdraw while the broker is silent", () => {
  it("does not wait behind an upload in flight", async () => {
    const r = rig();
    await seedKeeper(r.sink, { takeIndex: 0 });
    const inbox = await started(r);
    let release = () => {};
    const held = new Promise<void>((resolve) => {
      release = resolve;
    });
    const put = r.broker.put.bind(r.broker);
    r.broker.put = async (url, body) => {
      await held;
      return put(url, body);
    };
    await seedKeeper(r.sink, { takeIndex: 1, seed: 2 });
    r.filesChanged();
    await r.pause();
    const status = r.broker.status.bind(r.broker);
    r.broker.status = async (_auth, headers) =>
      headers.map(() => ({ kind: "unreachable" as const, retryAfterMs: null }));
    await inbox.tryNow();
    await r.pause();
    r.broker.status = status;
    await inbox.withdraw(0);
    for (let i = 0; i < 5; i += 1) {
      r.clock.advance(60_000);
      await r.pause();
    }
    const asked = calls(r, "withdraw");
    release();
    expect(asked).toBeGreaterThan(0);
  });
});
