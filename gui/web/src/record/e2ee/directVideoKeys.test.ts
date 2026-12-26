import { afterEach, describe, expect, it } from "vitest";
import {
  alsoForVideo,
  DirectVideoKeys,
  directVideoKeys,
} from "./directVideoKeys";
import { senderKey } from "./frameCrypto";

const roomKey = (fill: number) => new Uint8Array(32).fill(fill);
const iv = new Uint8Array(12);
const text = new TextEncoder().encode("a part");

const seal = (key: CryptoKey) =>
  crypto.subtle.encrypt({ name: "AES-GCM", iv }, key, text);
const opens = (key: CryptoKey | null, sealed: ArrayBuffer) =>
  key === null
    ? Promise.resolve(false)
    : crypto.subtle.decrypt({ name: "AES-GCM", iv }, key, sealed).then(
        () => true,
        () => false,
      );

afterEach(() => directVideoKeys.clear());

describe("DirectVideoKeys", () => {
  it("gives both pages one key per guest and epoch, apart from the live room's", async () => {
    const guest = new DirectVideoKeys();
    const host = new DirectVideoKeys();
    for (const keys of [guest, host]) {
      await keys.addRoomKey(1, roomKey(1));
      await keys.addRoomKey(2, roomKey(1));
    }
    await guest.setSendEpoch(1);
    const own = await guest.sendKey("g1");
    expect(own?.epoch).toBe(1);
    expect(own?.key.extractable).toBe(false);
    const sealed = await seal(own!.key);
    expect(await opens(await host.keyOf("g1", 1), sealed)).toBe(true);
    expect(await opens(await host.keyOf("g2", 1), sealed)).toBe(false);
    expect(await opens(await host.keyOf("g1", 2), sealed)).toBe(false);
    for (const media of ["audio", "video"] as const) {
      const live = await senderKey(roomKey(1), "g1", 1, media);
      expect(await opens(live, sealed)).toBe(false);
    }
  });

  it("has no key once an epoch is dropped or the room is left", async () => {
    const keys = new DirectVideoKeys();
    await keys.addRoomKey(1, roomKey(1));
    await keys.setSendEpoch(1);
    await keys.dropEpoch(1);
    expect(await keys.keyOf("g1", 1)).toBeNull();
    expect(await keys.sendKey("g1")).toBeNull();
    const late = keys.addRoomKey(2, roomKey(2));
    keys.clear();
    await late;
    expect(await keys.keyOf("g1", 2)).toBeNull();
  });

  it("is fed after the live connection, from a key wiped right after", async () => {
    const order: string[] = [];
    const sink = alsoForVideo({
      addRoomKey: async (_epoch, key) => {
        order.push(`add ${String(key[0])}`);
      },
      setSendEpoch: async () => {
        order.push("send");
        expect(await directVideoKeys.sendKey("g1")).toBeNull();
      },
      dropEpoch: async () => {
        order.push("drop");
      },
    });
    const key = roomKey(5);
    const added = sink.addRoomKey(1, key);
    key.fill(0);
    await added;
    await sink.setSendEpoch(1);
    const own = await directVideoKeys.sendKey("g1");
    const other = new DirectVideoKeys();
    await other.addRoomKey(1, roomKey(5));
    expect(await opens(await other.keyOf("g1", 1), await seal(own!.key))).toBe(
      true,
    );
    await sink.dropEpoch(1);
    expect(await directVideoKeys.sendKey("g1")).toBeNull();
    expect(order).toEqual(["add 5", "send", "drop"]);
  });
});
