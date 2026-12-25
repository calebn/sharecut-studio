import { Aes256Gcm, CipherSuite, HkdfSha256 } from "@hpke/core";
import { concatBytes, fixedBytes, suiteOfPublicKey } from "./wire";
import { XWing } from "./xwing";

function buffer(data: Uint8Array): ArrayBuffer {
  const copy = new ArrayBuffer(data.byteLength);
  new Uint8Array(copy).set(data);
  return copy;
}

/**
 * RFC 9180 base mode, single shot, with the X-Wing KEM, HKDF-SHA256 and
 * AES-256-GCM: suite 2, the only suite. A key that is not an X-Wing key is
 * refused before any wrap, so there is no classical fallback.
 */
export function hpkeSuite(publicKey: Uint8Array): CipherSuite {
  suiteOfPublicKey(publicKey);
  return new CipherSuite({
    kem: new XWing(),
    kdf: new HkdfSha256(),
    aead: new Aes256Gcm(),
  });
}

/** `ekm` fixes the encapsulation (64 bytes for X-Wing): tests only. */
export async function sealBase(
  publicKey: Uint8Array,
  info: Uint8Array,
  plaintext: Uint8Array,
  aad: Uint8Array,
  ekm?: Uint8Array,
): Promise<{ enc: Uint8Array; ct: Uint8Array }> {
  const suite = hpkeSuite(publicKey);
  const recipientPublicKey = await suite.kem.deserializePublicKey(
    buffer(publicKey),
  );
  const sender = await suite.createSenderContext({
    recipientPublicKey,
    info: buffer(info),
    ...(ekm ? { ekm: buffer(ekm) } : {}),
  });
  const ct = await sender.seal(buffer(plaintext), buffer(aad));
  return { enc: new Uint8Array(sender.enc), ct: new Uint8Array(ct) };
}

/** `enc || ct(32) || tag(16)`, the header's 1168-byte wrap of a content key. */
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
