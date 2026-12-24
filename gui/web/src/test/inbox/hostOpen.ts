import { Aes256Gcm, CipherSuite, HkdfSha256 } from "@hpke/core";
import { DhkemX25519HkdfSha256 } from "@hpke/dhkem-x25519";
import {
  bodyKey,
  headerHash,
  manifestKey,
  manifestSalt,
  wrapInfo,
} from "../../record/inbox/keys";
import {
  concatBytes,
  encodeHeader,
  encodeHeaderCore,
  type InboxHeader,
  type InboxManifest,
  manifestNonce,
  parseManifest,
  partCount,
  partNonce,
  SUITE_1,
} from "../../record/inbox/wire";
import { XWing } from "../../record/inbox/xwing";

/** The header's own suite: X25519 for suite 1, X-Wing for suite 2. */
const suite = (header: InboxHeader) =>
  new CipherSuite({
    kem:
      (header.suiteId ?? SUITE_1) === SUITE_1
        ? new DhkemX25519HkdfSha256()
        : new XWing(),
    kdf: new HkdfSha256(),
    aead: new Aes256Gcm(),
  });

function buffer(data: Uint8Array): ArrayBuffer {
  const copy = new ArrayBuffer(data.byteLength);
  new Uint8Array(copy).set(data);
  return copy;
}

/** What Studio does with a wrap: recover the content key with a secret key. */
export async function unwrapContentKey(
  secretKey: Uint8Array,
  header: InboxHeader,
  recipient: "inbox" | "recovery",
): Promise<Uint8Array> {
  const hpke = suite(header);
  const wrapped =
    recipient === "inbox" ? header.wrapInbox : header.wrapRecovery;
  const key = await hpke.kem.deserializePrivateKey(buffer(secretKey));
  const encSize = hpke.kem.encSize;
  const opened = await hpke.open(
    {
      recipientKey: key,
      enc: buffer(wrapped.subarray(0, encSize)),
      info: buffer(wrapInfo(encodeHeaderCore(header))),
    },
    buffer(wrapped.subarray(encSize)),
  );
  return new Uint8Array(opened);
}

async function gcmOpen(
  key: Uint8Array,
  nonce: Uint8Array,
  aad: Uint8Array,
  data: Uint8Array,
): Promise<Uint8Array> {
  const imported = await crypto.subtle.importKey(
    "raw",
    buffer(key),
    "AES-GCM",
    false,
    ["decrypt"],
  );
  const opened = await crypto.subtle.decrypt(
    { name: "AES-GCM", iv: buffer(nonce), additionalData: buffer(aad) },
    imported,
    buffer(data),
  );
  return new Uint8Array(opened);
}

export async function openManifest(
  ck: Uint8Array,
  header: InboxHeader,
  sealed: Uint8Array,
): Promise<InboxManifest> {
  const hash = headerHash(encodeHeader(header));
  const salt = sealed.subarray(0, 32);
  const body = await gcmOpen(
    manifestKey(ck, hash, salt),
    manifestNonce(),
    hash,
    sealed.subarray(32),
  );
  const expected = manifestSalt(ck, hash, body);
  if (!concatBytes(expected).every((value, i) => value === salt[i])) {
    throw new Error("manifest salt does not match its content");
  }
  return parseManifest(body, partCount(header.wavByteLength));
}

export async function openPart(
  ck: Uint8Array,
  header: InboxHeader,
  manifest: InboxManifest,
  seq: number,
  ciphertext: Uint8Array,
): Promise<Uint8Array> {
  const hash = headerHash(encodeHeader(header));
  return gcmOpen(
    bodyKey(ck, hash, manifest.partSha256),
    partNonce(seq, seq === partCount(header.wavByteLength) - 1),
    hash,
    ciphertext,
  );
}
