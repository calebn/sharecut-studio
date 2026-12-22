import { Aes256Gcm, CipherSuite, HkdfSha256 } from "@hpke/core";
import { DhkemX25519HkdfSha256 } from "@hpke/dhkem-x25519";
import { concatBytes, fixedBytes } from "./wire";

function buffer(data: Uint8Array): ArrayBuffer {
  const copy = new ArrayBuffer(data.byteLength);
  new Uint8Array(copy).set(data);
  return copy;
}

/**
 * RFC 9180 base mode, single shot: DHKEM(X25519, HKDF-SHA256), HKDF-SHA256,
 * AES-256-GCM. `ekm` fixes the ephemeral key and is for tests only.
 */
export async function sealBase(
  publicKey: Uint8Array,
  info: Uint8Array,
  plaintext: Uint8Array,
  aad: Uint8Array,
  ekm?: Uint8Array,
): Promise<{ enc: Uint8Array; ct: Uint8Array }> {
  const suite = new CipherSuite({
    kem: new DhkemX25519HkdfSha256(),
    kdf: new HkdfSha256(),
    aead: new Aes256Gcm(),
  });
  const recipientPublicKey = await suite.kem.deserializePublicKey(
    buffer(fixedBytes(publicKey, 32, "public key")),
  );
  const sender = await suite.createSenderContext({
    recipientPublicKey,
    info: buffer(info),
    ...(ekm ? { ekm: buffer(ekm) } : {}),
  });
  const ct = await sender.seal(buffer(plaintext), buffer(aad));
  return { enc: new Uint8Array(sender.enc), ct: new Uint8Array(ct) };
}

/** `enc(32) || ct(32) || tag(16)`, the header's 80-byte wrap of a content key. */
export async function wrapContentKey(
  publicKey: Uint8Array,
  info: Uint8Array,
  ck: Uint8Array,
  ekm?: Uint8Array,
): Promise<Uint8Array> {
  const sealed = await sealBase(
    publicKey,
    info,
    fixedBytes(ck, 32, "ck"),
    new Uint8Array(0),
    ekm,
  );
  return concatBytes(sealed.enc, sealed.ct);
}
