import { describe, expect, it } from "vitest";
import { epochNow, hostRoomKeys, type KeyStore } from "./hostRoomKeys";
import { hostFingerprint } from "./roomKeyWrap";

function memoryStore(): KeyStore & { data: Map<string, unknown> } {
  const data = new Map<string, unknown>();
  return {
    data,
    get: async (key) => data.get(key),
    set: async (key, value) => {
      data.set(key, value);
    },
  };
}

describe("the host's keys for a room (#6557)", () => {
  it("makes them once and gives the same ones back after a reload", async () => {
    const store = memoryStore();
    const first = await hostRoomKeys("s_1", store);
    // A reload: a new page reading the same kept data.
    const again = await hostRoomKeys("s_1", { ...store });
    expect(again.fingerprint).toBe(first.fingerprint);
    expect(again.linkSecret).toEqual(first.linkSecret);
    expect(first.fingerprint).toBe(
      await hostFingerprint(first.identity.publicKey),
    );
    expect(first.identity.signingKey.extractable).toBe(false);
    const other = await hostRoomKeys("s_2", store);
    expect(other.fingerprint).not.toBe(first.fingerprint);
  });

  it("makes new ones when what was kept is malformed or the store fails", async () => {
    const store = memoryStore();
    store.data.set("live-e2ee:s_3", { v: 1, publicKey: "x" });
    const made = await hostRoomKeys("s_3", store);
    expect(made.linkSecret.byteLength).toBe(32);
    const broken: KeyStore = {
      get: async () => {
        throw new Error("no database");
      },
      set: async () => {
        throw new Error("no database");
      },
    };
    const pageOnly = await hostRoomKeys("s_4", broken);
    expect(pageOnly.fingerprint).toHaveLength(43);
    // Not kept, but every link this page makes for the room carries the same ones.
    const later = await hostRoomKeys("s_4", broken);
    expect(later.fingerprint).toBe(pageOnly.fingerprint);
    expect(later.linkSecret).toEqual(pageOnly.linkSecret);
    expect(later.persisted).toBe(false);
  });

  it("never writes over kept keys it couldn't read", async () => {
    const store = memoryStore();
    const first = await hostRoomKeys("s_5", store);
    const kept = store.data.get("live-e2ee:s_5");
    let fail = true;
    const flaky: KeyStore = {
      get: async (key) => {
        if (fail) throw new Error("busy");
        return store.get(key);
      },
      set: (key, value) => store.set(key, value),
    };
    const pageOnly = await hostRoomKeys("s_5", flaky);
    expect(pageOnly.persisted).toBe(false);
    expect(store.data.get("live-e2ee:s_5")).toBe(kept);
    fail = false;
    const reloaded = await hostRoomKeys("s_5", { ...store });
    expect(reloaded.fingerprint).toBe(first.fingerprint);
  });

  it("takes the other tab's keys when its write won", async () => {
    const store = memoryStore();
    const theirs = await hostRoomKeys("s_6", memoryStore());
    const racing: KeyStore = {
      get: (key) => store.get(key),
      set: async (key, value) => {
        await store.set(key, value);
        // The other tab's write lands right after ours.
        const other = store.data.get(key) as Record<string, unknown>;
        store.data.set(key, {
          ...other,
          publicKey: theirs.identity.publicKey,
          signingKey: theirs.identity.signingKey,
        });
      },
    };
    const mine = await hostRoomKeys("s_6", racing);
    expect(mine.fingerprint).toBe(theirs.fingerprint);
    expect(mine.persisted).toBe(true);
  });

  it("hands each caller its own copy of the link secret", async () => {
    const store = memoryStore();
    const first = await hostRoomKeys("s_7", store);
    first.linkSecret.fill(0);
    const again = await hostRoomKeys("s_7", store);
    expect(again.linkSecret.some((b) => b !== 0)).toBe(true);
  });

  it("starts epochs from the clock, above any a host reached before", () => {
    const now = Date.UTC(2026, 11, 24, 6, 0, 0);
    expect(epochNow(now)).toBe((now - Date.UTC(2026, 0, 1)) / 1000);
    expect(epochNow(Date.UTC(2025, 0, 1))).toBe(1);
    // A host rotating every two seconds from a start can't pass a later start.
    const start = epochNow(now);
    const rotationsInAnHour = 3600 / 2;
    expect(start + rotationsInAnHour).toBeLessThan(epochNow(now + 3_600_000));
  });
});
