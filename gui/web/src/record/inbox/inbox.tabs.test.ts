/** Several tabs of one guest, each with its own page state. */
import { describe, expect, it } from "vitest";
import { FakeLocks } from "../../test/inbox/fakeLocks";
import { seedKeeper, seedRoomTone, wavOf } from "../../test/inbox/keeperRig";
import { fragmentOf, LINK, type Rig } from "../../test/inbox/rig";
import {
  calls,
  envelope,
  hexBytes,
  item,
  items,
  openAndAccept,
  setupRigs,
  started,
  swapped,
  tabs,
} from "../../test/inbox/scenarios";
import { roomToneWavPath } from "../keeper/store";
import type { InboxDeps } from "./ports";
import type { Signal } from "./schedule";
import { PCM_PART_BYTES, toHex } from "./wire";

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

async function second(r: Rig, overrides: Partial<InboxDeps>) {
  const inbox = r.client(overrides);
  await inbox.start();
  await r.settle();
  return inbox;
}

function puts(r: Rig): { most: number } {
  const seen = { most: 0 };
  let inFlight = 0;
  const put = r.broker.put.bind(r.broker);
  r.broker.put = async (url, body) => {
    seen.most = Math.max(seen.most, ++inFlight);
    await new Promise((resolve) => setTimeout(resolve, 20));
    inFlight -= 1;
    return put(url, body);
  };
  return seen;
}

describe("the sending tab acts for every tab", () => {
  it("polls while only a waiting tab is visible", async () => {
    const r = rig();
    const { fileSha256 } = await seedKeeper(r.sink);
    const locks = new FakeLocks();
    const shown = own(true);
    const first = await started(r, {
      ...tabs(r, locks),
      visible: shown.signal,
    });
    shown.set(false);
    const other = await second(r, {
      ...tabs(r, locks),
      visible: own(true).signal,
    });
    await r.settle();
    r.broker.land(envelope(r), hexBytes(fileSha256));
    await r.run(HOUR);
    expect(item(other).receipt.phase).toBe("saved");
    expect(item(first).receipt.phase).toBe("saved");
  });

  it("sends one part at a time while another tab is capturing", async () => {
    const r = rig();
    await seedKeeper(r.sink, { pcmLength: PCM_PART_BYTES * 3 + 10 });
    const locks = new FakeLocks();
    const seen = puts(r);
    await second(r, { ...tabs(r, locks), capturing: own(false).signal });
    const recording = await second(r, {
      ...tabs(r, locks),
      capturing: own(true).signal,
    });
    await openAndAccept(recording);
    await r.run(HOUR);
    expect(seen.most).toBe(1);
  });

  it("uploads nothing while another tab can reach the host", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    const locks = new FakeLocks();
    await second(r, { ...tabs(r, locks), hostReachable: own(false).signal });
    const inRoom = own(true);
    const room = await second(r, {
      ...tabs(r, locks),
      hostReachable: inRoom.signal,
    });
    await openAndAccept(room);
    await r.run(HOUR);
    expect(calls(r, "intent")).toBe(0);
    inRoom.set(false);
    await r.run(HOUR);
    expect(calls(r, "intent")).toBe(1);
  });

  it("stops counting a tab that has closed", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    const locks = new FakeLocks();
    await second(r, tabs(r, locks));
    const room = await second(r, {
      ...tabs(r, locks),
      hostReachable: own(true).signal,
    });
    await openAndAccept(room);
    await r.run(HOUR);
    expect(calls(r, "intent")).toBe(0);
    room.stop();
    await r.run(HOUR);
    expect(calls(r, "intent")).toBe(1);
  });
});

describe("acceptance", () => {
  it("binds the key set that was on screen, and says when keys changed", async () => {
    const r = rig();
    const first = r.client();
    await first.openLink(fragmentOf(LINK));
    await first.start();
    await r.settle();
    const shown = first.getSnapshot().needsAcceptance;
    expect(shown).toMatchObject({
      capabilityId: toHex(LINK.capabilityId),
      keysChanged: false,
    });
    r.clock.advance(1000);
    await r.client().openLink(fragmentOf(swapped()));
    const { DISCLOSURE_SHA } = await import("../../test/inbox/rig");
    await first.acceptDisclosure(shown?.linkKey ?? "", "Sam", DISCLOSURE_SHA);
    await r.settle();
    const accepted = (await first.store.links()).filter((l) => l.accepted);
    expect(accepted.map((l) => toHex(l.inboxPk))).toEqual([
      toHex(LINK.inboxPk),
    ]);
    expect(first.getSnapshot().needsAcceptance).toMatchObject({
      keysChanged: true,
    });
  });
});

describe("an action on a client that is not started", () => {
  it("reaches the sending tab at once", async () => {
    const r = rig();
    await seedKeeper(r.sink);
    const locks = new FakeLocks();
    await started(r, tabs(r, locks));
    await r.client(tabs(r, locks)).withdraw(0);
    await r.settle();
    expect(calls(r, "withdraw")).toBe(1);
    expect(items(r.client())).toEqual([]);
  });
});

describe("a waiting tab and room tone", () => {
  it("reads the same row as the sending tab, before and after a retake", async () => {
    const r = rig();
    await seedRoomTone(r.sink, 2000);
    const locks = new FakeLocks();
    const first = await started(r, tabs(r, locks));
    const other = await second(r, tabs(r, locks));
    await r.run(HOUR);
    expect(items(other)).toEqual(items(first));
    expect(item(other).receipt.offersLocalSave).toBe(true);
    await r.sink.write(
      roomToneWavPath("sess-1", "p_0a1b2c3d"),
      wavOf(2000, 77),
    );
    r.filesChanged();
    await r.run(HOUR);
    expect(items(other)).toEqual(items(first));
  });
});
