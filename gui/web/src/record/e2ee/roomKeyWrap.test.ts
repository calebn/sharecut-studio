import { describe, expect, it } from "vitest";
import { newRoomKey } from "./frameCrypto";
import {
  type ExchangeKeys,
  fromB64u,
  generateExchangeKeys,
  linkAuthKey,
  newLinkSecret,
  proveExchangeKey,
  toB64u,
  unwrapRoomKey,
  verifyExchangeKey,
  type WrappedRoomKey,
  wrapRoomKey,
} from "./roomKeyWrap";

const BEA = { roomId: "room1", participantId: "p_bea" };

async function setup() {
  const auth = await linkAuthKey(newLinkSecret());
  const bea = await generateExchangeKeys();
  const roomKey = newRoomKey();
  const wrapped = await wrapRoomKey(roomKey, 3, bea.publicKey, BEA, auth);
  return { auth, bea, roomKey, wrapped };
}

function flipB64u(text: string): string {
  const bytes = fromB64u(text);
  bytes[0] = (bytes[0] ?? 0) ^ 1;
  return toB64u(bytes);
}

describe("handing the room key to each person (#6557)", () => {
  it("only the person it was sealed for opens it", async () => {
    const { auth, bea, roomKey, wrapped } = await setup();
    expect(await unwrapRoomKey(wrapped, bea, BEA, auth)).toEqual(roomKey);
    const cy = await generateExchangeKeys();
    await expect(unwrapRoomKey(wrapped, cy, BEA, auth)).rejects.toThrow();
  });

  it("the private half never leaves the browser", async () => {
    const bea = await generateExchangeKeys();
    expect(bea.privateKey.extractable).toBe(false);
    expect(fromB64u(bea.publicKey).byteLength).toBe(65); // an uncompressed P-256 point
  });

  it("a relay without the link secret can't hand anyone a room key of its own", async () => {
    const { bea, auth } = await setup();
    const relayAuth = await linkAuthKey(newLinkSecret());
    const forged = await wrapRoomKey(
      newRoomKey(),
      3,
      bea.publicKey,
      BEA,
      relayAuth,
    );
    await expect(unwrapRoomKey(forged, bea, BEA, auth)).rejects.toThrow(
      "not sealed by the host",
    );
  });

  it("the host takes a person's public key only with their proof", async () => {
    const auth = await linkAuthKey(newLinkSecret());
    const bea = await generateExchangeKeys();
    const proof = await proveExchangeKey(bea.publicKey, BEA, auth);
    expect(await verifyExchangeKey(bea.publicKey, proof, BEA, auth)).toBe(true);
    // A relay swapping in its own key has no proof for it.
    const relay = await generateExchangeKeys();
    expect(await verifyExchangeKey(relay.publicKey, proof, BEA, auth)).toBe(
      false,
    );
    const relayAuth = await linkAuthKey(newLinkSecret());
    const relayProof = await proveExchangeKey(relay.publicKey, BEA, relayAuth);
    expect(
      await verifyExchangeKey(relay.publicKey, relayProof, BEA, auth),
    ).toBe(false);
    // Nor is a proof made for one person good for another.
    expect(
      await verifyExchangeKey(
        bea.publicKey,
        proof,
        { ...BEA, participantId: "p_cy" },
        auth,
      ),
    ).toBe(false);
    expect(await verifyExchangeKey(bea.publicKey, "!!", BEA, auth)).toBe(false);
  });

  it("a seal moved to another room, person or key id won't open", async () => {
    const { bea, auth, wrapped } = await setup();
    await expect(
      unwrapRoomKey(wrapped, bea, { ...BEA, roomId: "room2" }, auth),
    ).rejects.toThrow();
    await expect(
      unwrapRoomKey(wrapped, bea, { ...BEA, participantId: "p_cy" }, auth),
    ).rejects.toThrow();
    await expect(
      unwrapRoomKey({ ...wrapped, keyId: 4 }, bea, BEA, auth),
    ).rejects.toThrow();
  });

  it("any changed field won't open", async () => {
    const { bea, auth, wrapped } = await setup();
    for (const field of ["ephemeral", "iv", "sealed", "mac"] as const) {
      const changed: WrappedRoomKey = {
        ...wrapped,
        [field]: flipB64u(wrapped[field]),
      };
      await expect(unwrapRoomKey(changed, bea, BEA, auth)).rejects.toThrow();
    }
  });

  it("a seal is bound to the key it was made for, not just its private half", async () => {
    const { bea, auth, wrapped } = await setup();
    const other: ExchangeKeys = {
      privateKey: bea.privateKey,
      publicKey: (await generateExchangeKeys()).publicKey,
    };
    await expect(unwrapRoomKey(wrapped, other, BEA, auth)).rejects.toThrow();
  });

  it("each seal uses a fresh ephemeral key", async () => {
    const { auth, bea, roomKey } = await setup();
    const a = await wrapRoomKey(roomKey, 3, bea.publicKey, BEA, auth);
    const b = await wrapRoomKey(roomKey, 3, bea.publicKey, BEA, auth);
    expect(a.ephemeral).not.toBe(b.ephemeral);
    expect(a.sealed).not.toBe(b.sealed);
  });

  it("refuses bad input", async () => {
    const { auth, bea } = await setup();
    await expect(
      wrapRoomKey(new Uint8Array(8), 3, bea.publicKey, BEA, auth),
    ).rejects.toThrow(RangeError);
    await expect(
      wrapRoomKey(newRoomKey(), -1, bea.publicKey, BEA, auth),
    ).rejects.toThrow(RangeError);
    await expect(
      wrapRoomKey(newRoomKey(), 3, "not a key!", BEA, auth),
    ).rejects.toThrow();
    await expect(linkAuthKey(new Uint8Array(16))).rejects.toThrow(RangeError);
    expect(() => fromB64u("a+b")).toThrow(TypeError);
  });

  it("base64url round-trips every byte", () => {
    const all = Uint8Array.from({ length: 256 }, (_, i) => i);
    expect(fromB64u(toB64u(all))).toEqual(all);
    expect(toB64u(all)).not.toMatch(/[+/=]/);
  });
});
