import { Aes256Gcm, CipherSuite, HkdfSha256 } from "@hpke/core";
import { DhkemX25519HkdfSha256 } from "@hpke/dhkem-x25519";
import { concatBytes, fixedBytes, SUITE_1, suiteOfPublicKey } from "./wire";
import { XWing } from "./xwing";

function buffer(data: Uint8Array): ArrayBuffer {
  const copy = new ArrayBuffer(data.byteLength);
  new Uint8Array(copy).set(data);
  return copy;
}

/**
 * RFC 9180 base mode, single shot, with HKDF-SHA256 and AES-256-GCM. The KEM
 * is the suite's: DHKEM(X25519, HKDF-SHA256) for suite 1, X-Wing for suite 2.
 * The key's length names the suite, so an X-Wing key never gets a classical
 * wrap.
 */
export function hpkeSuite(publicKey: Uint8Array): CipherSuite {
  return new CipherSuite({
    kem:
      suiteOfPublicKey(publicKey) === SUITE_1
        ? new DhkemX25519HkdfSha256()
        : new XWing(),
    kdf: new HkdfSha256(),
    aead: new Aes256Gcm(),
  });
}

/** `ekm` fixes the encapsulation (32 bytes, or 64 for X-Wing): tests only. */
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

/**
 * `enc || ct(32) || tag(16)`, the header's wrap of a content key: 80 bytes in
 * suite 1, 1168 in suite 2.
 */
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
