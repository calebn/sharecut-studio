import { describe, expect, it } from "vitest";
import { newRoomKey } from "./frameCrypto";
import {
  EXCHANGE_KEY_CHARS,
  type ExchangeKeys,
  fromB64u,
  generateExchangeKeys,
  generateHostIdentity,
  hostFingerprint,
  isExchangeKey,
  linkAuthKey,
  newLinkSecret,
  proveExchangeKey,
  type SealTrust,
  toB64u,
  unwrapRoomKey,
  verifyExchangeKey,
  type WrappedRoomKey,
  wrapRoomKey,
} from "./roomKeyWrap";

const BEA = { roomId: "room1", participantId: "p_bea" };

async function setup(epoch = 3) {
  const host = await generateHostIdentity();
  const trust: SealTrust = {
    hostFingerprint: await hostFingerprint(host.publicKey),
    latest: null,
  };
  const bea = await generateExchangeKeys();
  const roomKey = newRoomKey();
  const wrapped = await wrapRoomKey(roomKey, epoch, bea.publicKey, BEA, host);
  return { host, trust, bea, roomKey, wrapped };
}

function flipB64u(text: string): string {
  const bytes = fromB64u(text);
  bytes[0] = (bytes[0] ?? 0) ^ 1;
  return toB64u(bytes);
}

describe("handing the room key to each person (#6557)", () => {
  it("only the person it was sealed for opens it, with its epoch and key id", async () => {
    const { trust, bea, roomKey, wrapped } = await setup(259);
    expect(wrapped.keyId).toBe(3); // 259 mod 256
    const opened = await unwrapRoomKey(wrapped, bea, BEA, trust);
    expect(opened).toMatchObject({ roomKey, epoch: 259, keyId: 3 });
    expect(fromB64u(opened.keyDigest).byteLength).toBe(32);
    const cy = await generateExchangeKeys();
    await expect(unwrapRoomKey(wrapped, cy, BEA, trust)).rejects.toThrow();
  });

  it("the private halves never leave the browser", async () => {
    const bea = await generateExchangeKeys();
    const host = await generateHostIdentity();
    expect(bea.privateKey.extractable).toBe(false);
    expect(host.signingKey.extractable).toBe(false);
    const [point = "", kem = ""] = bea.publicKey.split(".");
    expect(fromB64u(point).byteLength).toBe(65); // an uncompressed P-256 point
    expect(fromB64u(kem).byteLength).toBe(1184); // an ML-KEM-768 public key
    expect(bea.publicKey).toHaveLength(EXCHANGE_KEY_CHARS);
  });

  it("needs both halves of the hybrid to open: P-256 and ML-KEM-768", async () => {
    const { bea, trust, wrapped } = await setup();
    const stranger = await generateExchangeKeys();
    // Someone who broke P-256 (holds its private half) still lacks ML-KEM's.
    const pointOnly: ExchangeKeys = { ...bea, kemSecret: stranger.kemSecret };
    await expect(
      unwrapRoomKey(wrapped, pointOnly, BEA, trust),
    ).rejects.toThrow();
    // And a flaw in ML-KEM alone still leaves P-256.
    const kemOnly: ExchangeKeys = { ...bea, privateKey: stranger.privateKey };
    await expect(unwrapRoomKey(wrapped, kemOnly, BEA, trust)).rejects.toThrow();
    expect((await unwrapRoomKey(wrapped, bea, BEA, trust)).epoch).toBe(3);
  });

  it("an exchange key needs a valid ML-KEM-768 half", async () => {
    const bea = await generateExchangeKeys();
    const [point = "", kem = ""] = bea.publicKey.split(".");
    expect(await isExchangeKey(bea.publicKey)).toBe(true);
    expect(await isExchangeKey(point)).toBe(false);
    expect(await isExchangeKey(`${point}.${kem.slice(0, -8)}`)).toBe(false);
    // FIPS 203's key check: a coefficient that isn't reduced is refused.
    const unreduced = toB64u(new Uint8Array(1184).fill(0xff));
    expect(await isExchangeKey(`${point}.${unreduced}`)).toBe(false);
    expect(await isExchangeKey(`${point}.${kem}.${kem}`)).toBe(false);
  });

  it("only the host the link names can hand out a room key", async () => {
    const { bea, trust } = await setup();
    // Anyone else, the relay or a guest holding the link, signs with another key.
    const other = await generateHostIdentity();
    const forged = await wrapRoomKey(
      newRoomKey(),
      3,
      bea.publicKey,
      BEA,
      other,
    );
    await expect(unwrapRoomKey(forged, bea, BEA, trust)).rejects.toThrow(
      "not sealed by the host",
    );
    // Naming the real host's key without its signature fails too.
    const { host } = await setup();
    const borrowed: WrappedRoomKey = { ...forged, host: host.publicKey };
    await expect(
      unwrapRoomKey(borrowed, bea, BEA, {
        ...trust,
        hostFingerprint: await hostFingerprint(host.publicKey),
      }),
    ).rejects.toThrow("not sealed by the host");
  });

  it("an older seal can't roll the room key back", async () => {
    const { host, trust, bea } = await setup();
    const old = await wrapRoomKey(newRoomKey(), 4, bea.publicKey, BEA, host);
    const fresh = await wrapRoomKey(newRoomKey(), 5, bea.publicKey, BEA, host);
    const opened = await unwrapRoomKey(fresh, bea, BEA, trust);
    const held: SealTrust = {
      ...trust,
      latest: { epoch: 5, keyDigest: opened.keyDigest },
    };
    await expect(unwrapRoomKey(old, bea, BEA, held)).rejects.toThrow(
      "older room key",
    );
    // The same seal again opens to the same key.
    await expect(unwrapRoomKey(fresh, bea, BEA, held)).resolves.toBeTruthy();
    // A raised epoch with the old signature fails the signature.
    await expect(
      unwrapRoomKey({ ...old, epoch: 6, keyId: 6 }, bea, BEA, held),
    ).rejects.toThrow("not sealed by the host");
    await expect(
      unwrapRoomKey({ ...fresh, keyId: 6 }, bea, BEA, held),
    ).rejects.toThrow("key id");
  });

  it("a second, different room key for an epoch already held is refused", async () => {
    const { host, trust, bea, wrapped } = await setup(7);
    const opened = await unwrapRoomKey(wrapped, bea, BEA, trust);
    const held: SealTrust = {
      ...trust,
      latest: { epoch: 7, keyDigest: opened.keyDigest },
    };
    // Say two host tabs each made a key for epoch 7.
    const twin = await wrapRoomKey(newRoomKey(), 7, bea.publicKey, BEA, host);
    await expect(unwrapRoomKey(twin, bea, BEA, held)).rejects.toThrow(
      "different room key",
    );
  });

  it("the host takes a person's public key only with their proof", async () => {
    const auth = await linkAuthKey(newLinkSecret());
    const bea = await generateExchangeKeys();
    const proof = await proveExchangeKey(bea.publicKey, BEA, auth);
    expect(await verifyExchangeKey(bea.publicKey, proof, BEA, auth)).toBe(true);
    // A relay without the link swapping in its own key has no proof for it.
    const relay = await generateExchangeKeys();
    expect(await verifyExchangeKey(relay.publicKey, proof, BEA, auth)).toBe(
      false,
    );
    const relayAuth = await linkAuthKey(newLinkSecret());
    const relayProof = await proveExchangeKey(relay.publicKey, BEA, relayAuth);
    expect(
      await verifyExchangeKey(relay.publicKey, relayProof, BEA, auth),
    ).toBe(false);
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

  it("a seal moved to another room or person won't open", async () => {
    const { bea, trust, wrapped } = await setup();
    await expect(
      unwrapRoomKey(wrapped, bea, { ...BEA, roomId: "room2" }, trust),
    ).rejects.toThrow();
    await expect(
      unwrapRoomKey(wrapped, bea, { ...BEA, participantId: "p_cy" }, trust),
    ).rejects.toThrow();
  });

  it("any changed field won't open", async () => {
    const { bea, trust, wrapped } = await setup();
    for (const field of [
      "ephemeral",
      "kem",
      "iv",
      "sealed",
      "signature",
      "host",
    ] as const) {
      const changed: WrappedRoomKey = {
        ...wrapped,
        [field]: flipB64u(wrapped[field]),
      };
      await expect(unwrapRoomKey(changed, bea, BEA, trust)).rejects.toThrow();
    }
  });

  it("a seal is bound to the key it was made for, not just its private half", async () => {
    const { bea, trust, wrapped } = await setup();
    const other: ExchangeKeys = {
      privateKey: bea.privateKey,
      kemSecret: bea.kemSecret,
      publicKey: (await generateExchangeKeys()).publicKey,
    };
    await expect(unwrapRoomKey(wrapped, other, BEA, trust)).rejects.toThrow();
  });

  it("each seal uses a fresh ephemeral key", async () => {
    const { host, bea, roomKey } = await setup();
    const a = await wrapRoomKey(roomKey, 3, bea.publicKey, BEA, host);
    const b = await wrapRoomKey(roomKey, 3, bea.publicKey, BEA, host);
    expect(a.ephemeral).not.toBe(b.ephemeral);
    expect(a.kem).not.toBe(b.kem);
    expect(a.sealed).not.toBe(b.sealed);
  });

  it("refuses bad input", async () => {
    const { host, bea } = await setup();
    await expect(
      wrapRoomKey(new Uint8Array(8), 3, bea.publicKey, BEA, host),
    ).rejects.toThrow(RangeError);
    for (const epoch of [-1, 1.5, 2 ** 32]) {
      await expect(
        wrapRoomKey(newRoomKey(), epoch, bea.publicKey, BEA, host),
      ).rejects.toThrow(RangeError);
    }
    await expect(
      wrapRoomKey(newRoomKey(), 3, "not a key!", BEA, host),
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
