import { describe, expect, it } from "vitest";
import { newRoomKey } from "./frameCrypto";
import {
  fromB64u,
  generateExchangeKeys,
  toB64u,
  unwrapRoomKey,
  type WrappedRoomKey,
  wrapRoomKey,
} from "./roomKeyWrap";

const BEA = { roomId: "room1", participantId: "p_bea" };

describe("handing the room key to each person (#6557)", () => {
  it("only the person it was sealed for opens it", async () => {
    const bea = await generateExchangeKeys();
    const cy = await generateExchangeKeys();
    const roomKey = newRoomKey();
    const wrapped = await wrapRoomKey(roomKey, 3, bea.publicKey, BEA);
    expect(await unwrapRoomKey(wrapped, bea.privateKey, BEA)).toEqual(roomKey);
    await expect(unwrapRoomKey(wrapped, cy.privateKey, BEA)).rejects.toThrow();
  });

  it("the private half never leaves the browser", async () => {
    const bea = await generateExchangeKeys();
    expect(bea.privateKey.extractable).toBe(false);
    expect(fromB64u(bea.publicKey).byteLength).toBe(65); // an uncompressed P-256 point
  });

  it("a seal moved to another room, person or key id won't open", async () => {
    const bea = await generateExchangeKeys();
    const wrapped = await wrapRoomKey(newRoomKey(), 3, bea.publicKey, BEA);
    await expect(
      unwrapRoomKey(wrapped, bea.privateKey, { ...BEA, roomId: "room2" }),
    ).rejects.toThrow();
    await expect(
      unwrapRoomKey(wrapped, bea.privateKey, { ...BEA, participantId: "p_cy" }),
    ).rejects.toThrow();
    await expect(
      unwrapRoomKey({ ...wrapped, keyId: 4 }, bea.privateKey, BEA),
    ).rejects.toThrow();
  });

  it("a changed seal won't open", async () => {
    const bea = await generateExchangeKeys();
    const wrapped = await wrapRoomKey(newRoomKey(), 3, bea.publicKey, BEA);
    const bytes = fromB64u(wrapped.sealed);
    bytes[0] = (bytes[0] ?? 0) ^ 1;
    const changed: WrappedRoomKey = { ...wrapped, sealed: toB64u(bytes) };
    await expect(unwrapRoomKey(changed, bea.privateKey, BEA)).rejects.toThrow();
  });

  it("each seal uses a fresh ephemeral key", async () => {
    const bea = await generateExchangeKeys();
    const roomKey = newRoomKey();
    const a = await wrapRoomKey(roomKey, 3, bea.publicKey, BEA);
    const b = await wrapRoomKey(roomKey, 3, bea.publicKey, BEA);
    expect(a.ephemeral).not.toBe(b.ephemeral);
    expect(a.sealed).not.toBe(b.sealed);
  });

  it("refuses bad input", async () => {
    const bea = await generateExchangeKeys();
    await expect(
      wrapRoomKey(new Uint8Array(8), 3, bea.publicKey, BEA),
    ).rejects.toThrow(RangeError);
    await expect(
      wrapRoomKey(newRoomKey(), -1, bea.publicKey, BEA),
    ).rejects.toThrow(RangeError);
    await expect(
      wrapRoomKey(newRoomKey(), 3, "not a key!", BEA),
    ).rejects.toThrow();
    expect(() => fromB64u("a+b")).toThrow(TypeError);
  });

  it("base64url round-trips every byte", () => {
    const all = Uint8Array.from({ length: 256 }, (_, i) => i);
    expect(fromB64u(toB64u(all))).toEqual(all);
    expect(toB64u(all)).not.toMatch(/[+/=]/);
  });
});
