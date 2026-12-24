import { describe, expect, it } from "vitest";
import {
  generateHostIdentity,
  hostFingerprint,
  newLinkSecret,
} from "./roomKeyWrap";
import { readRoomLinkKeys, withRoomLinkKeys } from "./roomLink";

async function keys() {
  const identity = await generateHostIdentity();
  return {
    hostFingerprint: await hostFingerprint(identity.publicKey),
    linkSecret: newLinkSecret(),
  };
}

describe("the invite link's encryption part (#6557)", () => {
  it("goes in the fragment and reads back", async () => {
    const k = await keys();
    const url = withRoomLinkKeys("https://rec.example/r/abc?t=1", k);
    const parsed = new URL(url);
    expect(parsed.search).toBe("?t=1");
    expect(parsed.hash.startsWith("#e2ee=")).toBe(true);
    const back = readRoomLinkKeys(parsed.hash);
    expect(back?.hostFingerprint).toBe(k.hostFingerprint);
    expect(back?.linkSecret).toEqual(k.linkSecret);
  });

  it("keeps other fragment parts and replaces an earlier one", async () => {
    const first = await keys();
    const second = await keys();
    const once = withRoomLinkKeys("https://rec.example/r/abc#lang=en", first);
    const twice = withRoomLinkKeys(once, second);
    const hash = new URL(twice).hash;
    expect(hash.startsWith("#lang=en&e2ee=")).toBe(true);
    expect(hash.match(/e2ee=/g)).toHaveLength(1);
    expect(readRoomLinkKeys(hash)?.hostFingerprint).toBe(
      second.hostFingerprint,
    );
  });

  it("reads nothing from a fragment without it, or with it malformed", async () => {
    const k = await keys();
    const good = new URL(withRoomLinkKeys("https://x.example/", k)).hash;
    const [fp, secret] = good.slice("#e2ee=".length).split(".");
    for (const hash of [
      "",
      "#",
      "#lang=en",
      "#e2ee=",
      `#e2ee=${fp}`,
      `#e2ee=${fp}.${secret}.extra`,
      `#e2ee=short.${secret}`,
      `#e2ee=${fp}.${secret?.slice(0, 10)}`,
      `#e2ee=${fp}.${secret?.slice(0, -1)}+`,
      `#e2ee=${fp}.${secret}&e2ee=${fp}.${secret}`,
      `#e2ee%3D${fp}.${secret}`,
    ]) {
      expect(readRoomLinkKeys(hash)).toBeNull();
    }
  });

  it("refuses to write keys that aren't the right shape", async () => {
    const k = await keys();
    expect(() =>
      withRoomLinkKeys("https://x.example/", { ...k, hostFingerprint: "abc" }),
    ).toThrow(RangeError);
    expect(() =>
      withRoomLinkKeys("https://x.example/", {
        ...k,
        linkSecret: new Uint8Array(8),
      }),
    ).toThrow(RangeError);
  });
});
