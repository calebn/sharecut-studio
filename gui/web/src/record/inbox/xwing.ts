import {
  KemId,
  type KemInterface,
  NotSupportedError,
  type RecipientContextParams,
  type SenderContextParams,
} from "@hpke/core";
import { ml_kem768_x25519 } from "@noble/post-quantum/hybrid.js";
import { XWING_ENC_LEN, XWING_PK_LEN } from "./wire";

/**
 * X-Wing (draft-connolly-cfrg-xwing-kem: ML-KEM-768 and X25519 joined by a
 * SHA3-256 combiner) as an HPKE KEM for `@hpke/core`, which takes any KEM
 * object. HPKE KEM id 0x647A, the id cryptography's MLKEM768-X25519 uses, so
 * Studio opens what this seals. `@noble/post-quantum`'s `ml_kem768_x25519` is
 * X-Wing: a 32-byte seed expanded with SHAKE256 into the ML-KEM-768 seed and
 * the X25519 secret, keys `pk_M || pk_X` and ciphertexts `ct_M || ct_X`.
 */

export const XWING_SEED_LEN = 32;
/** Caller randomness for one encapsulation: 32 for ML-KEM, 32 for X25519. */
export const XWING_ESEED_LEN = 64;

/** The raw bytes of an X-Wing key, in the CryptoKey shape `@hpke/core` passes around. */
export class XWingKey implements CryptoKey {
  readonly algorithm: KeyAlgorithm = { name: "X-Wing" };
  readonly extractable = true;
  readonly usages: KeyUsage[] = [];
  readonly type: KeyType;
  readonly raw: Uint8Array;

  constructor(type: "public" | "private", raw: Uint8Array) {
    const size = type === "public" ? XWING_PK_LEN : XWING_SEED_LEN;
    if (!(raw instanceof Uint8Array) || raw.length !== size) {
      throw new Error(`an X-Wing ${type} key is ${size} bytes`);
    }
    this.type = type;
    this.raw = raw.slice();
  }
}

function bytesOf(data: ArrayBufferLike | ArrayBufferView): Uint8Array {
  return ArrayBuffer.isView(data)
    ? new Uint8Array(data.buffer, data.byteOffset, data.byteLength).slice()
    : new Uint8Array(data).slice();
}

function buffer(data: Uint8Array): ArrayBuffer {
  const copy = new ArrayBuffer(data.byteLength);
  new Uint8Array(copy).set(data);
  return copy;
}

function keyOf(key: CryptoKey, type: "public" | "private"): XWingKey {
  if (!(key instanceof XWingKey) || key.type !== type) {
    throw new Error(`not an X-Wing ${type} key`);
  }
  return key;
}

export class XWing implements KemInterface {
  readonly id = KemId.XWing;
  readonly secretSize = 32;
  readonly encSize = XWING_ENC_LEN;
  readonly publicKeySize = XWING_PK_LEN;
  readonly privateKeySize = XWING_SEED_LEN;

  async serializePublicKey(key: CryptoKey): Promise<ArrayBuffer> {
    return buffer(keyOf(key, "public").raw);
  }

  async deserializePublicKey(
    key: ArrayBufferLike | ArrayBufferView,
  ): Promise<CryptoKey> {
    return new XWingKey("public", bytesOf(key));
  }

  async serializePrivateKey(key: CryptoKey): Promise<ArrayBuffer> {
    return buffer(keyOf(key, "private").raw);
  }

  async deserializePrivateKey(
    key: ArrayBufferLike | ArrayBufferView,
  ): Promise<CryptoKey> {
    return new XWingKey("private", bytesOf(key));
  }

  async importKey(
    format: "raw" | "jwk",
    key: ArrayBuffer | JsonWebKey,
    isPublic = true,
  ): Promise<CryptoKey> {
    if (format !== "raw" || !(key instanceof ArrayBuffer)) {
      throw new NotSupportedError("X-Wing keys are raw bytes");
    }
    return new XWingKey(isPublic ? "public" : "private", new Uint8Array(key));
  }

  async generateKeyPair(): Promise<CryptoKeyPair> {
    const seed = crypto.getRandomValues(new Uint8Array(XWING_SEED_LEN));
    return this.pairOf(seed);
  }

  async deriveKeyPair(): Promise<CryptoKeyPair> {
    throw new NotSupportedError("the inbox derives X-Wing seeds itself");
  }

  /** The key pair of a 32-byte X-Wing seed. */
  pairOf(seed: Uint8Array): CryptoKeyPair {
    const privateKey = new XWingKey("private", seed);
    const publicKey = new XWingKey(
      "public",
      ml_kem768_x25519.getPublicKey(privateKey.raw),
    );
    return { privateKey, publicKey };
  }

  /** `ekm`, 64 bytes, fixes the encapsulation and is for tests only. */
  async encap(
    params: SenderContextParams,
  ): Promise<{ sharedSecret: ArrayBuffer; enc: ArrayBuffer }> {
    const { ekm } = params;
    if (ekm !== undefined && !(ekm instanceof ArrayBuffer)) {
      throw new NotSupportedError("X-Wing takes raw encapsulation randomness");
    }
    const randomness =
      ekm === undefined
        ? crypto.getRandomValues(new Uint8Array(XWING_ESEED_LEN))
        : new Uint8Array(ekm);
    if (randomness.length !== XWING_ESEED_LEN) {
      throw new Error("X-Wing encapsulation randomness is 64 bytes");
    }
    const recipient = keyOf(params.recipientPublicKey, "public");
    const { cipherText, sharedSecret } = ml_kem768_x25519.encapsulate(
      recipient.raw,
      randomness,
    );
    return { sharedSecret: buffer(sharedSecret), enc: buffer(cipherText) };
  }

  async decap(params: RecipientContextParams): Promise<ArrayBuffer> {
    const key =
      "privateKey" in params.recipientKey
        ? params.recipientKey.privateKey
        : params.recipientKey;
    const enc = bytesOf(params.enc);
    if (enc.length !== XWING_ENC_LEN) {
      throw new Error("an X-Wing ciphertext is 1120 bytes");
    }
    return buffer(ml_kem768_x25519.decapsulate(enc, keyOf(key, "private").raw));
  }
}
